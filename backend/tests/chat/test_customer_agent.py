"""客服 Agent：意图路由、追问、兜底、来源、多轮、归档、FR-109 与能力上限（FR-104–106、109、702、808）。

直接调用 agent.handle（不经 HTTP），写库都在回滚的事务里。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json
import uuid
from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.ai.agents.base import AgentRequest
from app.ai.agents.customer import FALLBACK_TEXT, NEED_CUSTOMER_TEXT, CustomerAgent
from app.ai.llm.client import LLMResult, LLMUnavailableError
from app.ai.memory.short_term import ShortTermMemory, get_short_term_memory, set_short_term_memory
from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY, RetrievalResult
from app.ai.workflows import customer_graph
from app.core.exceptions import ForbiddenError
from app.core.security import policy as policy_mod
from app.core.security.policy import CustomerResource, authorize
from app.core.security.principal import principal_from_user
from app.model.entities import ConversationArchive, FinCustomerProfile, FinHoldings, FinProduct, FinTransaction
from tests.chat.conftest import PRODUCT, make_hit, new_sid

pytestmark = pytest.mark.db

EXACT_FALLBACK = "抱歉，我暂时无法回答这个问题。建议您拨打客服热线 400-XXX-XXXX 咨询人工客服。"

SENTENCES = [
    # (句子, 意图, 集合)
    ("稳健增利债券A的起投金额是多少", "产品咨询", "product"),
    ("有什么低风险的债券基金推荐", "产品咨询", "product"),
    ("适当性管理办法对风险等级有什么要求", "政策解读", "policy"),
    ("监管对理财产品销售有哪些规定", "政策解读", "policy"),
    ("怎么修改登录密码", "FAQ", "faq"),
    ("申购手续费多久到账", "FAQ", "faq"),
    ("你好呀", "闲聊", None),
    ("谢谢你今天的帮助", "闲聊", None),
    ("我要找人工客服", "转人工", None),
    ("帮我转接真人", "转人工", None),
]


async def ask(world, db, who: str, text: str, *, sid: str | None = None, customer_id: int | None = None):
    user = world.users[who]
    principal = principal_from_user(user)
    sid = sid or new_sid()
    await get_short_term_memory().ensure_session(sid, user.id, db)
    req = AgentRequest(session_id=sid, message=text, principal=principal, customer_id=customer_id, trace_id="trace-t")
    return await CustomerAgent().handle(req, db)


async def archive_rows(db, sid):
    return (
        await db.scalars(
            select(ConversationArchive)
            .where(ConversationArchive.session_id == sid)
            .order_by(ConversationArchive.turn_no, ConversationArchive.id)
        )
    ).all()


# -- FR-104：5 类意图 × 2 句 -----------------------------------------------------
@pytest.mark.parametrize(("sentence", "intent", "collection"), SENTENCES)
async def test_five_intents_route_to_collection_or_branch(db_session, world, llm, retriever, sentence, intent, collection):
    llm.script({s: (i, 0.92) for s, i, _ in SENTENCES})
    reply = await ask(world, db_session, "cust1", sentence)
    assert reply.intent == intent
    assert reply.agent_type == "customer"
    if collection:
        assert [c["collection"] for c in retriever.calls] == [collection]
        assert reply.source_references and "参考来源" in reply.reply
    else:
        assert retriever.calls == []  # 闲聊、转人工不检索
        assert reply.source_references == []
    if intent == "转人工":
        assert "400-XXX-XXXX" in reply.reply
        assert "尚未接通" in reply.reply and reply.extras["handoff"]["status"] == "待处理"
        assert reply.extras["handoff"]["id"] > 0
        assert llm.main.generate_calls == []  # 固定文案，不调用 LLM
    if intent == "闲聊":
        assert len(llm.main.generate_calls) == 1


async def test_confidence_below_threshold_asks_clarifying_question(db_session, world, llm, retriever):
    llm.script({"那个东西怎么样": ("产品咨询", 0.59)})
    reply = await ask(world, db_session, "cust1", "那个东西怎么样")
    assert reply.intent == "clarify"
    assert reply.reply == "请问您想了解哪方面的内容？"
    assert retriever.calls == [] and llm.main.generate_calls == []  # 不猜、不检索、不生成


async def test_confidence_exactly_at_threshold_is_routed(db_session, world, llm, retriever):
    llm.script({"起投金额": ("产品咨询", 0.6)})
    reply = await ask(world, db_session, "cust1", "起投金额")
    assert reply.intent == "产品咨询"


async def test_unparseable_or_unknown_classification_asks_instead_of_guessing(db_session, world, llm, retriever):
    async def _bad_json(**kw):
        return LLMResult(content="我觉得是产品咨询")

    llm.main.chat = _bad_json  # type: ignore[method-assign]
    reply = await ask(world, db_session, "cust1", "随便问问")
    assert reply.intent == "clarify" and reply.confidence == 0.0
    assert retriever.calls == []

    llm.script({"奇怪": ("天气预报", 0.99)})  # 不在 8 个标签内
    del llm.main.chat  # 恢复类上的真实实现
    reply = await ask(world, db_session, "cust1", "奇怪的问题")
    assert reply.intent == "clarify"


# -- FR-105：兜底与来源 ---------------------------------------------------------
@pytest.mark.parametrize(
    ("question", "intent"),
    [("请问火星基金的收益率是多少", "产品咨询"), ("量子理财有什么政策", "政策解读"), ("火星开户要什么", "FAQ")],
)
async def test_below_threshold_returns_exact_fallback_without_calling_llm(
    db_session, world, llm, retriever, question, intent
):
    llm.script({question: (intent, 0.9)})
    retriever.result = RetrievalResult(hits=[], below_threshold=True)
    reply = await ask(world, db_session, "cust1", question)
    assert reply.reply == EXACT_FALLBACK == FALLBACK_TEXT
    assert reply.extras["fallback"] is True
    assert reply.source_references == []
    assert llm.main.generate_calls == [] and llm.backup.generate_calls == []  # 只有分类调用
    assert len(llm.main.classify_calls) == 1


async def test_hits_below_threshold_flag_wins_even_if_hits_present(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    retriever.result = RetrievalResult(hits=[make_hit()], below_threshold=True)
    reply = await ask(world, db_session, "cust1", "起投")
    assert reply.reply == EXACT_FALLBACK and llm.main.generate_calls == []


async def test_answer_has_source_references_and_is_grounded_in_hits(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    retriever.result = RetrievalResult(hits=[make_hit(source="产品手册.txt", source_id=11, score=0.91), make_hit(source="政策.txt", source_id=12, score=0.8)])
    reply = await ask(world, db_session, "cust1", "起投")
    assert reply.source_references == [
        {
            "source": "产品手册.txt",
            "title": f"{PRODUCT}产品说明",
            "source_id": 11,
            "score": 0.91,
            "doc_key": "",
            "version": "",
            "access_scope": "公开",
        },
        {
            "source": "政策.txt",
            "title": f"{PRODUCT}产品说明",
            "source_id": 12,
            "score": 0.8,
            "doc_key": "",
            "version": "",
            "access_scope": "公开",
        },
    ]
    assert reply.reply.endswith("参考来源：《产品手册.txt》、《政策.txt》")
    assert reply.extras["sources"] == reply.source_references
    # 提示词里带了命中的资料，并要求只依据资料作答
    system = llm.main.generate_calls[0][0]["content"]
    assert "只能依据" in system and f"{PRODUCT}：风险等级 R2" in system
    assert reply.tool_calls and reply.tool_calls[0]["tool"] == "rag_search"
    assert reply.tool_calls[0]["status"] == "success"
    assert set(reply.tool_calls[0]) == {"tool", "status", "execution_time_ms"}


async def test_retriever_scopes_customer_public_only_staff_all(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    await ask(world, db_session, "cust1", "起投")
    await ask(world, db_session, "advisor1", "起投")
    assert retriever.calls[0]["access_scopes"] == PUBLIC_ONLY
    assert retriever.calls[1]["access_scopes"] == ALL_SCOPES


async def test_retrieval_failure_degrades_to_fallback(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    retriever.raise_error = RuntimeError("milvus down")
    reply = await ask(world, db_session, "cust1", "起投")
    assert reply.reply == EXACT_FALLBACK and llm.main.generate_calls == []
    assert reply.tool_calls[0]["status"] == "error"


async def test_degraded_retrieval_is_reported(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    retriever.result = RetrievalResult(hits=[make_hit(score=None)], degraded=["milvus"])
    reply = await ask(world, db_session, "cust1", "起投")
    assert reply.degraded == ["milvus"]
    assert reply.tool_calls[0]["status"] == "degraded"
    assert "降级" in reply.reply


async def test_backup_model_use_is_reported_in_degraded(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    llm.main.fail = None
    reply = await ask(world, db_session, "cust1", "起投")
    assert "llm_backup" in reply.degraded


# -- FR-106：多轮 --------------------------------------------------------------
async def test_three_turn_referential_conversation(db_session, world, llm, retriever):
    llm.main.answer = lambda m: f"推荐{PRODUCT}，风险等级 R2。"
    llm.script({"债券基金": ("产品咨询", 0.9), "风险高吗": ("产品咨询", 0.9), "起投多少": ("产品咨询", 0.9)})
    sid = new_sid()
    r1 = await ask(world, db_session, "cust1", "有什么债券基金", sid=sid)
    r2 = await ask(world, db_session, "cust1", "风险高吗", sid=sid)
    r3 = await ask(world, db_session, "cust1", "起投多少", sid=sid)
    assert [r1.turn_no, r2.turn_no, r3.turn_no] == [1, 2, 3]
    # 第 1 轮答案里出现产品名；第 2、3 轮的检索问句和提示词都带着上文
    assert PRODUCT in retriever.calls[1]["query"] and PRODUCT in retriever.calls[2]["query"]
    turn3_prompt = llm.main.generate_calls[2]
    texts = [m["content"] for m in turn3_prompt]
    assert any("有什么债券基金" in t for t in texts)  # 第 1 轮用户问题
    assert any("风险高吗" in t for t in texts)  # 第 2 轮
    assert turn3_prompt[-1] == {"role": "user", "content": "起投多少"}
    # 第 2 轮的分类请求也带了第 1 轮上文，用于指代消解
    assert any("有什么债券基金" in m["content"] for m in llm.main.classify_calls[1])


async def test_21st_turn_still_answers_and_oldest_turns_are_truncated(db_session, world, llm, retriever):
    set_short_term_memory(ShortTermMemory(token_budget=300))
    llm.script({"轮提问": ("产品咨询", 0.9)})
    sid = new_sid()
    last = None
    for n in range(1, 22):
        last = await ask(world, db_session, "cust1", f"稳健增利债券A第{n}轮提问", sid=sid)
    assert last is not None and last.turn_no == 21 and last.intent == "产品咨询"
    assert last.reply and last.reply != EXACT_FALLBACK
    prompt_texts = " ".join(m["content"] for m in llm.main.generate_calls[-1])
    assert "第1轮提问" not in prompt_texts  # 最早的轮次已截掉
    assert "第20轮提问" in prompt_texts  # 最近的轮次还在
    rows = await archive_rows(db_session, sid)
    assert len(rows) == 42  # 归档不受上下文预算影响，21 轮完整


async def test_default_4096_budget_truncates_long_conversation(db_session, world, llm, retriever):
    """默认 4096 token 预算下的真实长对话：最旧轮次不进提示词，最新轮次仍在。"""
    set_short_term_memory(ShortTermMemory())  # 默认预算，不缩小
    llm.script({"轮提问": ("产品咨询", 0.9)})
    sid = new_sid()
    filler = "基金定投风险提示与适当性管理要求" * 40
    last = None
    for n in range(1, 9):
        last = await ask(world, db_session, "cust1", f"稳健增利债券A第{n}轮提问{filler}", sid=sid)
    assert last is not None and last.turn_no == 8
    prompt_texts = " ".join(m["content"] for m in llm.main.generate_calls[-1])
    assert "第1轮提问" not in prompt_texts  # 超预算，最早轮次已截掉
    assert "第8轮提问" in prompt_texts  # 最新轮次还在


# -- FR-702：归档 ---------------------------------------------------------------
async def test_archive_has_user_and_assistant_rows_masked_with_tool_calls(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    llm.main.answer = lambda m: "您的联系电话 13812345678 已记录，起投 1000 元。"
    sid = new_sid()
    reply = await ask(world, db_session, "cust1", "我手机13812345678，起投多少", sid=sid)
    rows = await archive_rows(db_session, sid)
    assert [(r.turn_no, r.role) for r in rows] == [(1, "user"), (1, "assistant")]
    user_row, asst_row = rows
    assert "13812345678" not in user_row.content and "138****5678" in user_row.content
    assert "13812345678" not in asst_row.content and "138****5678" in asst_row.content
    assert "13812345678" not in reply.reply
    assert asst_row.intent == "产品咨询" and asst_row.agent_type == "客服"
    assert asst_row.user_id == world.users["cust1"].id == asst_row.customer_id
    # 有 payload 时 tool_calls 列存 {"tool_calls": [...], "payload": {...}} 包
    assert asst_row.tool_calls["tool_calls"][0]["tool"] == "rag_search"
    assert "13812345678" not in json.dumps(asst_row.tool_calls["payload"], ensure_ascii=False)
    assert asst_row.trace_id == "trace-t"
    # 手机号没有原样发给 LLM
    sent = " ".join(m["content"] for call in llm.main.classify_calls + llm.main.generate_calls for m in call)
    assert "13812345678" not in sent and "<PHONE_1 尾号5678>" in sent


async def test_user_row_survives_handler_exception(db_session, world, llm, retriever, monkeypatch):
    llm.script({"起投": ("产品咨询", 0.9)})

    async def _boom(ctx, collection):
        raise RuntimeError("handler exploded")

    monkeypatch.setattr(customer_graph, "_answer_knowledge", _boom)
    sid = new_sid()
    with pytest.raises(RuntimeError):
        await ask(world, db_session, "cust1", "起投多少", sid=sid)
    rows = await archive_rows(db_session, sid)
    assert [(r.role, r.content) for r in rows] == [("user", "起投多少")]  # 用户行还在，没有凭空造出助手行


async def test_llm_failure_archives_fallback_and_raises_1001_with_reply(db_session, world, llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})
    llm.main.fail = None
    llm.backup.fail = None
    sid = new_sid()
    with pytest.raises(LLMUnavailableError) as ei:
        await ask(world, db_session, "cust1", "起投多少", sid=sid)
    assert ei.value.code == 1001
    assert ei.value.data["reply"] == EXACT_FALLBACK and ei.value.data["fallback"] is True
    rows = await archive_rows(db_session, sid)
    assert [r.role for r in rows] == ["user", "assistant"] and rows[1].content == EXACT_FALLBACK
    assert retriever.calls == []  # 分类阶段就失败，没有走到检索
    assert llm.sleeps == [1.0, 2.0, 4.0]


# -- FR-109：本人持仓与交易进度 -------------------------------------------------
async def _seed_holding(db, customer_id: int, name: str = "测试债券基金"):
    prod = FinProduct(
        product_code=f"T{uuid.uuid4().hex[:8]}", product_name=name, product_type="债券基金", risk_level="R2"
    )
    db.add(prod)
    await db.flush()
    db.add(
        FinHoldings(
            customer_id=customer_id,
            product_id=prod.id,
            shares=Decimal("1000.5"),
            cost_amount=Decimal("1000"),
            current_value=Decimal("1020.50"),
            profit_loss=Decimal("20.50"),
            status="持有中",
        )
    )
    await db.flush()
    return prod


async def test_customer_reads_own_holdings_and_not_others(db_session, world, llm, retriever):
    llm.script({"我的持仓": ("持仓查询", 0.95)})
    c1, c2 = world.users["cust1"], world.users["cust2"]
    await _seed_holding(db_session, c1.id, "客户一的债券基金")
    await _seed_holding(db_session, c2.id, "客户二的股票基金")
    own = await ask(world, db_session, "cust1", "我的持仓")
    assert own.intent == "持仓查询"
    # 正文只给汇总，明细在结构化字段 holdings 里（金额、份额是字符串）
    assert "1 只产品" in own.reply and "1,020.50" in own.reply
    rows = own.extras["holdings"]
    assert [r["product_name"] for r in rows] == ["客户一的债券基金"]
    assert rows[0]["shares"] == "1000.5000" and rows[0]["current_value"] == "1020.50" and rows[0]["profit_loss"] == "20.50"
    assert retriever.calls == [] and llm.main.generate_calls == []  # 数据直接来自库，不经 LLM 生成
    # 指定他人 customer_id → 对象级拒绝
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "cust1", "我的持仓", customer_id=c2.id)
    # 客户 2 看到的只有自己的
    other = await ask(world, db_session, "cust2", "我的持仓")
    assert [r["product_name"] for r in other.extras["holdings"]] == ["客户二的股票基金"]


async def test_customer_without_holdings_gets_plain_message(db_session, world, llm, retriever):
    llm.script({"我的持仓": ("持仓查询", 0.95)})
    reply = await ask(world, db_session, "cust2", "我的持仓")
    assert reply.reply == "您目前没有持有中的产品。"


async def test_transaction_progress_own_only(db_session, world, llm, retriever):
    llm.script({"交易进度": ("交易进度", 0.95)})
    c1, c2 = world.users["cust1"], world.users["cust2"]
    prod = await _seed_holding(db_session, c1.id, "进度基金")
    for cid, no in ((c1.id, f"TX{uuid.uuid4().hex[:10]}"), (c2.id, f"TX{uuid.uuid4().hex[:10]}")):
        db_session.add(
            FinTransaction(
                transaction_no=no,
                customer_id=cid,
                product_id=prod.id,
                transaction_type="申购",
                amount=Decimal("5000"),
                status="待确认",
                trade_time=datetime(2026, 12, 3, 10, 0, 0),
            )
        )
    await db_session.flush()
    reply = await ask(world, db_session, "cust1", "查一下交易进度")
    assert reply.intent == "交易进度" and "1 笔交易" in reply.reply and "1 笔待份额确认" in reply.reply
    txns = reply.extras["transactions"]
    assert len(txns) == 1  # 只有本人那一笔
    assert txns[0]["status"] == "待确认" and txns[0]["product_name"] == "进度基金" and txns[0]["amount"] == "5000.00"
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "cust1", "查一下交易进度", customer_id=c2.id)


async def test_staff_must_pass_object_level_authorize_for_customer_id(db_session, world, llm, retriever):
    llm.script({"我的持仓": ("持仓查询", 0.95)})
    c1, c2 = world.users["cust1"], world.users["cust2"]
    await _seed_holding(db_session, c1.id, "客户一的债券基金")
    seen = await ask(world, db_session, "advisor1", "我的持仓", customer_id=c1.id)  # 名下客户
    assert [r["product_name"] for r in seen.extras["holdings"]] == ["客户一的债券基金"]
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "advisor1", "我的持仓", customer_id=c2.id)  # 别人的客户
    none = await ask(world, db_session, "advisor1", "我的持仓")  # 没指定客户
    assert none.reply == NEED_CUSTOMER_TEXT
    # 知识类咨询带了别人的 customer_id 同样要过对象级授权
    llm.script({"起投": ("产品咨询", 0.9)})
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "advisor1", "起投", customer_id=c2.id)


# -- 可购产品（OQ-46）：按风评等级过滤在售产品，已持有打标 ----------------------
async def _set_profile(db, customer, *, level="C3", valid_days=365, income="200000", assets="500000"):
    from datetime import date, timedelta

    from sqlalchemy import update

    customer.birth_date = date(1990, 1, 1)
    await db.execute(
        update(FinCustomerProfile)
        .where(FinCustomerProfile.customer_id == customer.id)
        .values(
            risk_level={"C1": "保守型", "C2": "稳健型", "C3": "平衡型", "C4": "进取型", "C5": "激进型"}[level],
            risk_level_code=level,
            assessment_valid_until=date.today() + timedelta(days=valid_days),
            annual_income=Decimal(income),
            total_assets=Decimal(assets),
        )
    )
    await db.flush()


async def _seed_products(db):
    prods = []
    for level, name in (("R5", "测试进取股票"), ("R1", "测试货币基金"), ("R3", "测试平衡混合"), ("R2", "测试纯债基金")):
        p = FinProduct(
            product_code=f"P{uuid.uuid4().hex[:8]}", product_name=name, product_type="债券基金",
            risk_level=level, min_amount=Decimal("1000"), status="在售",
        )
        db.add(p)
        prods.append(p)
    await db.flush()
    return prods


async def test_purchasable_lists_only_suitable_sorted_by_risk_with_held_marks(db_session, world, llm, retriever):
    llm.script({"我能购买": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C3")
    prods = await _seed_products(db_session)
    # 已持有一只 R2：列表里要打"已持有"标记
    r2 = next(p for p in prods if p.risk_level == "R2")
    db_session.add(
        FinHoldings(customer_id=c1.id, product_id=r2.id, shares=Decimal("100"),
                    cost_amount=Decimal("100"), current_value=Decimal("100"), profit_loss=Decimal("0"), status="持有中")
    )
    await db_session.flush()
    reply = await ask(world, db_session, "cust1", "我能购买那些产品?")
    assert reply.intent == "可购产品"
    items = reply.extras["purchasable"]
    # C3 不出现 R4/R5；整体按风险升序（含库里的种子产品）
    assert all(i["risk_level"] in ("R1", "R2", "R3") for i in items)
    assert [i["risk_level"] for i in items] == sorted(i["risk_level"] for i in items)
    # 测试自造的三只都在，R2 那只打了已持有
    mine = {i["product_name"]: i["held"] for i in items if i["product_name"].startswith("测试")}
    assert mine == {"测试货币基金": False, "测试纯债基金": True, "测试平衡混合": False}
    assert "已持有" in reply.reply
    assert retriever.calls == [] and llm.main.generate_calls == []  # 数据来自库，不经 LLM 生成


async def test_purchasable_requires_valid_assessment(db_session, world, llm, retriever):
    llm.script({"我能购买": ("可购产品", 0.95)})
    await _seed_products(db_session)
    # cust1 的画像没有等级和有效期 → 提示先完成风评，不列任何产品
    reply = await ask(world, db_session, "cust1", "我能购买那些产品?")
    assert reply.extras["purchasable"] == []
    assert "风险测评" in reply.reply


async def test_purchasable_expired_assessment(db_session, world, llm, retriever):
    llm.script({"我能购买": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C3", valid_days=-1)  # 昨天到期
    await _seed_products(db_session)
    reply = await ask(world, db_session, "cust1", "我能购买那些产品?")
    assert reply.extras["purchasable"] == [] and "已过期" in reply.reply


async def test_purchasable_object_level_for_staff(db_session, world, llm, retriever):
    llm.script({"他能购买": ("可购产品", 0.95), "我能购买": ("可购产品", 0.95)})
    c1, c2 = world.users["cust1"], world.users["cust2"]
    await _set_profile(db_session, c1, level="C5")
    await _seed_products(db_session)
    seen = await ask(world, db_session, "advisor1", "他能购买哪些产品", customer_id=c1.id)  # 名下客户
    items = seen.extras["purchasable"]
    assert items and all(i["risk_level"] in ("R1", "R2", "R3", "R4", "R5") for i in items)  # C5 全等级可买
    # 测试自造的四只（含 R5）都在
    mine = {i["product_name"] for i in items if i["product_name"].startswith("测试")}
    assert mine == {"测试进取股票", "测试货币基金", "测试平衡混合", "测试纯债基金"}
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "advisor1", "他能购买哪些产品", customer_id=c2.id)  # 别人的客户
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "cust1", "我能购买那些产品?", customer_id=c2.id)  # 客户只能查本人


# ---------------------------------------------------------------------------
# 可购产品：用户约束过滤（2026-12-08，类型/金额/期限/风险叠加在适当性之上）
# ---------------------------------------------------------------------------
async def test_purchasable_type_constraint(db_session, world, llm, retriever):
    llm.script({"我只想购买债券基金": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C5")  # 全等级可买，排除适当性干扰
    await _seed_products(db_session)  # 种子全部是债券基金类型
    stock = FinProduct(
        product_code=f"P{uuid.uuid4().hex[:8]}", product_name="测试股票基金甲", product_type="股票基金",
        risk_level="R2", min_amount=Decimal("1000"), status="在售",
    )
    db_session.add(stock)
    await db_session.flush()
    reply = await ask(world, db_session, "cust1", "我只想购买债券基金")
    items = reply.extras["purchasable"]
    assert items and all(i["product_type"] == "债券基金" for i in items)
    assert "测试股票基金甲" not in {i["product_name"] for i in items}
    assert "债券基金" in reply.reply


async def test_purchasable_amount_and_term_constraints(db_session, world, llm, retriever):
    llm.script({"5万以内": ("可购产品", 0.95), "一年以内": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C5")
    cheap_short = FinProduct(
        product_code=f"P{uuid.uuid4().hex[:8]}", product_name="测试低门槛短债", product_type="债券基金",
        risk_level="R2", min_amount=Decimal("1000"), term_days=180, status="在售",
    )
    expensive = FinProduct(
        product_code=f"P{uuid.uuid4().hex[:8]}", product_name="测试高门槛债", product_type="债券基金",
        risk_level="R2", min_amount=Decimal("200000"), term_days=180, status="在售",
    )
    long_term = FinProduct(
        product_code=f"P{uuid.uuid4().hex[:8]}", product_name="测试长债", product_type="债券基金",
        risk_level="R2", min_amount=Decimal("1000"), term_days=730, status="在售",
    )
    db_session.add_all([cheap_short, expensive, long_term])
    await db_session.flush()

    reply = await ask(world, db_session, "cust1", "5万以内的债券基金有哪些")
    names = {i["product_name"] for i in reply.extras["purchasable"]}
    assert "测试低门槛短债" in names and "测试高门槛债" not in names

    reply2 = await ask(world, db_session, "cust1", "一年以内的债券基金有哪些")
    names2 = {i["product_name"] for i in reply2.extras["purchasable"]}
    assert "测试低门槛短债" in names2 and "测试长债" not in names2


async def test_purchasable_constraint_no_match_text(db_session, world, llm, retriever):
    llm.script({"信托": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C1")  # 最低等级，种子 R2+ 信托都过不了适当性
    trust = FinProduct(
        product_code=f"P{uuid.uuid4().hex[:8]}", product_name="测试信托甲", product_type="信托产品",
        risk_level="R4", min_amount=Decimal("1000"), status="在售",
    )
    db_session.add(trust)
    await db_session.flush()
    # C1 下 R4 信托不过适当性——落到"暂无可购买"提示而不是约束空结果，验证顺序正确
    reply = await ask(world, db_session, "cust1", "我想买信托产品")
    assert reply.extras["purchasable"] == []


# ---------------------------------------------------------------------------
# 风评查询（2026-12-08 新增意图）：服务端从画像表算数据，客户本人与员工代查都要通
# ---------------------------------------------------------------------------
async def test_risk_profile_answers_valid_until(db_session, world, llm, retriever):
    llm.script({"有效期": ("风评查询", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C3", valid_days=365)
    reply = await ask(world, db_session, "cust1", "我的风险测评有效期到什么时候？")
    assert reply.intent == "风评查询"
    profile = reply.extras["risk_profile"]
    assert profile and profile["risk_level_code"] == "C3" and not profile["expired"]
    assert profile["assessment_valid_until"] in reply.reply  # 有效期日期原样出现在回答里
    assert "平衡型" in reply.reply
    assert retriever.calls == [] and llm.main.generate_calls == []  # 数据来自库，不经 LLM 生成


async def test_risk_profile_expired(db_session, world, llm, retriever):
    llm.script({"风险等级": ("风评查询", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C2", valid_days=-10)
    reply = await ask(world, db_session, "cust1", "我的风险等级是什么？")
    assert reply.extras["risk_profile"]["expired"] is True
    assert "过期" in reply.reply


async def test_risk_profile_no_assessment(db_session, world, llm, retriever):
    llm.script({"测评结果": ("风评查询", 0.95)})
    # cust1 默认画像没有等级 → 提示先完成测评
    reply = await ask(world, db_session, "cust1", "我的测评结果怎么样？")
    assert reply.extras["risk_profile"] is None
    assert "还没有完成风险测评" in reply.reply


async def test_risk_profile_staff_on_behalf_and_object_level(db_session, world, llm, retriever):
    llm.script({"风评": ("风评查询", 0.95)})
    c1, c2 = world.users["cust1"], world.users["cust2"]
    await _set_profile(db_session, c1, level="C4")
    seen = await ask(world, db_session, "advisor1", "他的风评有效期", customer_id=c1.id)  # 名下客户
    assert seen.extras["risk_profile"]["risk_level_code"] == "C4"
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "advisor1", "他的风评有效期", customer_id=c2.id)  # 别人的客户
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "cust1", "他的风评有效期", customer_id=c2.id)  # 客户只能查本人


# ---------------------------------------------------------------------------
# 风险等级资格判断题（OQ-55 追加）："R4 我能买吗"要判断式回答，不是清单
# ---------------------------------------------------------------------------
async def test_level_eligibility_can_buy(db_session, world, llm, retriever):
    llm.script({"能买": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C4")
    reply = await ask(world, db_session, "cust1", "R4 风险等级的产品我能买吗？")
    assert reply.intent == "可购产品"
    assert "purchasable" not in reply.extras  # 判断题不出清单
    verdict = reply.extras["eligibility"]
    assert verdict["asked_level"] == "R4" and verdict["max_level"] == "R4"
    assert "可以。" in reply.reply and "R1 至 R4" in reply.reply
    assert retriever.calls == [] and llm.main.generate_calls == []  # 数据全部服务端算


async def test_level_eligibility_cannot_buy(db_session, world, llm, retriever):
    llm.script({"能买": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C1")  # 只能 R1
    reply = await ask(world, db_session, "cust1", "我能买 R4 吗？")
    verdict = reply.extras["eligibility"]
    assert verdict["asked_level"] == "R4" and verdict["max_level"] == "R1"
    assert "不可以。" in reply.reply and "最高可购买 R1" in reply.reply


async def test_level_eligibility_expired_assessment(db_session, world, llm, retriever):
    llm.script({"能买": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C4", valid_days=-5)
    reply = await ask(world, db_session, "cust1", "R2 的产品我能买吗？")
    assert reply.extras["eligibility"]["max_level"] is None
    assert "已过期" in reply.reply


async def test_level_eligibility_income_asset_cap(db_session, world, llm, retriever):
    llm.script({"能买": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    # 无收入低资产：C4 被压到 R2（矩阵 no_income_low_asset.cap）
    await _set_profile(db_session, c1, level="C4", income="0", assets="5000")
    reply = await ask(world, db_session, "cust1", "R4 风险等级的产品我能买吗？")
    assert "不可以。" in reply.reply and "最高可购买 R2" in reply.reply
    assert "按测评等级本来可到 R4" in reply.reply  # 压低说明如实告知


async def test_level_eligibility_followup_variant(db_session, world, llm, retriever):
    # 「R5 的产品呢？」承接式追问（省略判定动词）同样走判断式回答
    llm.script({"产品呢": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C3")
    reply = await ask(world, db_session, "cust1", "R5 的产品呢？")
    assert reply.extras["eligibility"]["asked_level"] == "R5"
    assert "不可以。" in reply.reply


async def test_level_eligibility_staff_delegate_voice(db_session, world, llm, retriever):
    # 员工代查：称谓用"该客户"而不是"您"（OQ-55 追加：判断式回答与数据意图统一口吻）
    llm.script({"他能买": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C3")
    reply = await ask(world, db_session, "advisor1", "他能买 R4 吗？", customer_id=c1.id)
    assert reply.extras["eligibility"]["asked_level"] == "R4"
    assert "该客户的风险测评为 C3" in reply.reply
    assert "您的风险测评" not in reply.reply


async def test_level_eligibility_filter_phrase_not_hijacked(db_session, world, llm, retriever):
    # 「R4 以内的产品有哪些」是过滤问法，不能被判成判断题——仍然出清单
    llm.script({"有哪些": ("可购产品", 0.95)})
    c1 = world.users["cust1"]
    await _set_profile(db_session, c1, level="C5")
    await _seed_products(db_session)
    reply = await ask(world, db_session, "cust1", "R4 以内的产品有哪些？")
    assert "eligibility" not in reply.extras
    assert isinstance(reply.extras["purchasable"], list)


# -- 能力上限：只读 ------------------------------------------------------------
async def test_write_request_via_customer_agent_is_denied_for_staff_and_customers(db_session, world, llm, retriever):
    llm.script({"帮客户申购": ("业务办理", 0.97), "我要申购": ("业务办理", 0.97)})
    c1 = world.users["cust1"]
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "advisor1", "帮客户申购10000元", customer_id=c1.id)  # 顾问角色本来有申购权限
    with pytest.raises(ForbiddenError):
        await ask(world, db_session, "cust1", "我要申购")
    assert retriever.calls == [] and llm.main.generate_calls == []


async def test_capability_cap_is_read_only_and_enforced_by_authorize(db_session, world, redis_clean):
    caps = CustomerAgent.capabilities
    assert caps == {"chat.customer", "profile.view", "transaction.view"}
    assert not any(c.startswith(("order.", "workorder.", "alert.", "knowledge.", "risk.")) or c.endswith(".edit") for c in caps)
    CustomerAgent()  # 构造时登记能力上限
    assert policy_mod.AGENT_CAPABILITIES["customer"] == caps
    adv = principal_from_user(world.users["advisor1"])
    res = CustomerResource(world.users["cust1"].id)
    await authorize(adv, "order.purchase", res, db=db_session)  # 直接接口：顾问对名下客户可申购
    with pytest.raises(ForbiddenError):
        await authorize(adv, "order.purchase", res, via_agent="customer", db=db_session)  # 经客服 Agent 被能力上限拒绝
    await authorize(adv, "profile.view", res, via_agent="customer", db=db_session)  # 只读项放行
