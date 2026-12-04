// Mock 对话 handler：把原来散落在各页面的业务判断收拢到这里。
// 返回与 /api/chat 一致的 data，并附带 display_blocks 供页面按纯文本渲染。

import {
  customers, customerById, products, initialAlerts, workOrders,
  findCustomerByToken, findCustomerByPhoneSuffix, resolveCustomerFromText,
  knowledgeDocs, CONFIRM_THRESHOLDS, CONFIRM_TTL_MS, RAG_THRESHOLDS,
  FUSION_WEIGHTS, graphCompareCases, buildSqlResult,
} from '../../data/mock.js'
import { checkSuitability, SUITABILITY_RULE_VERSION } from '../../utils/suitability.js'
import { gradeAlert, AML_RULES, RULE_MAP } from '../../utils/risk.js'
import { validateSql } from '../../utils/sql.js'
import { maskPhone, maskText } from '../../utils/masking.js'
import { extractAmount, extractShares, exceedThreshold, formatMinor } from '../../utils/amount.js'
import { requestId, traceId, nextSerial, digest, nowText } from '../../utils/common.js'
import { mockState } from './index.js'

const ok = (data, message = 'success') => ({ code: 200, message, data, trace_id: traceId() })
const fail = (code, message, data = null) => ({ code, message, data, trace_id: traceId() })

const PERMISSIONS = {
  purchase: ['advisor'], redeem: ['advisor'], transfer: ['manager'],
  risk_reassess: ['advisor'], info_update: ['manager'], product_query: ['advisor'],
  suspicious_report: ['risk'], workorder_create: ['manager'],
}
const INTENT_PATTERNS = [
  ['risk_reassess', /风险测评|风评|重新测评|重做测评|重测/],
  ['suspicious_report', /可疑|上报.*交易|洗钱线索/],
  ['workorder_create', /工单|投诉|建议单/],
  ['info_update', /手机号|联系电话|联系信息|邮箱|地址.*(改|更新)|信息变更|修改.*(手机|地址|邮箱)/],
  ['transfer', /转账|转到|转给|汇给/],
  ['redeem', /赎回/],
  ['purchase', /申购|购买|买入|购入/],
  ['product_query', /起投|净值|产品.*(查询|详情)|查产品|产品列表/],
]
const INTENT_LABEL = {
  purchase: '产品申购', redeem: '产品赎回', transfer: '客户转账',
  risk_reassess: '风评重做', info_update: '信息更新', product_query: '产品查询',
  suspicious_report: '可疑上报', workorder_create: '工单创建',
}
const ROLE_LABEL = {
  customer: '客户', advisor: '理财顾问', manager: '客户经理',
  risk: '风控专员', analyst: '内部员工', admin: '管理员',
}

function detectIntent(q) {
  for (const [intent, re] of INTENT_PATTERNS) if (re.test(q)) return intent
  return null
}

function baseData(payload, intent, reply, blocks) {
  return {
    session_id: payload?.session_id || requestId(),
    turn_no: payload?.turn_no || 1,
    agent_type: payload?.agent_type || 'customer',
    intent: intent || 'clarify',
    confidence: intent ? 0.92 : 0.45,
    reply: maskText(reply),
    source_references: [],
    tool_calls: [],
    suggestions: [],
    degraded: [],
    display_blocks: blocks || [{ type: 'text', content: maskText(reply) }],
  }
}

// ---------- 业务操作 Agent ----------
function operatorChat(payload, q) {
  const role = payload?.role || 'advisor'
  const userName = payload?.user_name || '演示身份'
  let intent = detectIntent(q)
  if (!intent) return ok(baseData(payload, null, '未识别到业务操作意图。支持：申购、赎回、转账、风评重做、信息更新、产品查询、可疑上报、工单创建。'))

  const allowed = PERMISSIONS[intent] || []
  if (!allowed.includes(role)) {
    const msg = `【403】当前身份「${ROLE_LABEL[role] || role}」无权执行「${INTENT_LABEL[intent]}」。允许角色：${allowed.map((r) => ROLE_LABEL[r]).join('、')}。`
    return fail(403, msg, baseData(payload, intent, msg, [
      { type: 'danger', content: msg },
      { type: 'notice', content: 'RBAC 校验在服务端参数提取之后、业务执行之前完成；身份只取自 Token。' },
    ]))
  }

  const hit = resolveCustomerFromText(q, { phoneSuffix: q.match(/(\d{4})(?=\D|$)/)?.[1] || '' })
  if (hit?.ambiguous) {
    const msg = `检测到 2 位同名客户「${hit.name}」，请提供手机号后 4 位区分，确定前不会执行任何操作。`
    return ok(baseData(payload, intent, msg, [{ type: 'text', content: msg }]))
  }
  const customerId = hit?.id || payload?.customer_id || 'A'
  const c = customerById(customerId)
  if (!c) return fail(404, '客户不存在')

  const amount = intent === 'redeem' ? null : extractAmount(q)
  const shares = intent === 'redeem' ? extractShares(q) : null
  const valueMinor = intent === 'redeem' ? shares : amount
  const threshold = CONFIRM_THRESHOLDS[intent] ?? Infinity
  const isShares = intent === 'redeem'

  if (intent === 'product_query') {
    const p = products.find((x) => q.includes(x.name.replace('XX', 'xx'))) || products[0]
    const blocks = [{ type: 'result', title: '产品信息', rows: [['产品', p.name], ['风险等级', p.risk], ['预期年化', p.return], ['起投金额', p.min], ['期限', p.term]] }]
    return ok(baseData(payload, intent, `${p.name} 风险等级 ${p.risk}，起投 ${p.min}。`, blocks))
  }
  if (intent === 'risk_reassess') {
    const blocks = [{ type: 'result', title: '已跳转风评问卷', rows: [['客户', c.name], ['问卷', '16 题 · 0–100 分五档'], ['回写', '提交后同步画像并使缓存失效']] }]
    return ok(baseData(payload, intent, '已跳转风评问卷。', blocks))
  }
  if (intent === 'info_update') {
    const phone = q.match(/1[3-9]\d{9}/)?.[0]
    if (!phone) return ok(baseData(payload, intent, '请提供要更新的手机号（11 位数字）。'))
    const blocks = [{ type: 'result', title: '联系信息已更新（模拟）', rows: [['客户', c.name], ['新手机号', maskPhone(phone)], ['留痕', '已写入审计与信息变更工单']] }]
    return ok(baseData(payload, intent, '联系信息已更新。', blocks))
  }
  if (intent === 'suspicious_report') {
    const msg = '可疑上报只能在关联预警处置为“已确认”之后发起。'
    return fail(400, msg, baseData(payload, intent, msg, [{ type: 'danger', content: `【400】${msg}` }]))
  }
  if (intent === 'workorder_create') {
    const orderType = /风评重做/.test(q) ? '风评重做' : /投诉|建议/.test(q) ? '投诉建议' : null
    if (!orderType) return ok(baseData(payload, intent, '手工创建工单只支持“投诉建议”和“风评重做”两类。'))
    const blocks = [{ type: 'result', title: '工单已创建', rows: [['客户', c.name], ['类型', orderType], ['状态', '待处理'], ['优先级', '普通']] }]
    return ok(baseData(payload, intent, '工单已创建。', blocks))
  }

  if (valueMinor === null) {
    const msg = `已识别意图「${INTENT_LABEL[intent]}」，但缺少必要参数。请问${isShares ? '赎回份额' : '金额'}是多少？`
    return ok(baseData(payload, intent, msg, [{ type: 'text', content: msg }]))
  }
  const productName = q.match(/XX[\u4e00-\u9fa5A-Za-z0-9]+/)?.[0]
  const p = intent === 'transfer'
    ? { code: 'TRANSFER', name: '客户资金划转', risk: 'R1' }
    : products.find((x) => productName && q.toLowerCase().includes(x.name.toLowerCase().replace('xx', ''))) || products[0]
  const check = checkSuitability(c, p, { operation: intent })
  if (check.code !== 200) {
    const msg = `【${check.code}】${check.reason}（${check.reason_code}）`
    return fail(1005, msg, baseData(payload, intent, msg, [{ type: 'danger', content: msg }]))
  }

  const display = formatMinor(valueMinor, isShares)
  const rows = [
    ['意图', INTENT_LABEL[intent]], ['客户', `${c.name}（${c.formalCode}）`], ['产品', p.name],
    [isShares ? '份额' : '金额', display],
  ]
  if (exceedThreshold(valueMinor, threshold, isShares)) {
    const token = digest({ intent, customerId, amount: valueMinor, nonce: traceId() })
    const expiresAt = Date.now() + CONFIRM_TTL_MS
    const msg = `${display} 超过二次确认阈值，需要二次确认后执行。`
    // 服务端保存待确认记录；/operation/confirm 会校验令牌后生成流水
    mockState.confirmations.set(token, {
      token, intent, customer_id: customerId, amount: String(Number(valueMinor) / (isShares ? 10000 : 100)),
      operator: userName, expiresAt, transaction_no: nextSerial('TXN'),
    })
    return ok(baseData(payload, intent, msg, [
      { type: 'text', content: msg },
      { type: 'confirm', title: INTENT_LABEL[intent], rows, expiresAt, token, tip: '请点击“确认执行”；超时、换人或参数变更均需重新发起。' },
    ]))
  }
  const serial = nextSerial('TXN')
  rows.push(['流水号', serial], ['状态', '已受理 · 待清算'])
  return ok(baseData(payload, intent, `操作已受理，流水号 ${serial}。`, [
    { type: 'result', title: '操作已受理', rows },
  ]))
}

// ---------- 客服 Agent ----------
function customerChat(payload, q) {
  const c = customerById(payload?.customer_id || 'A')
  if (/持仓|市值|资产|本金/.test(q)) {
    if (!c) return fail(404, '请先完成风险测评')
    const self = payload?.role === 'customer'
    const rows = c.holdings.map((h) => [h.name, h.risk, self ? `¥ ${h.value.toLocaleString('zh-CN')}` : h.value >= 1000000 ? '¥ 100 万以上' : '¥ 10 万以上', `${h.ratio}%`])
    const blocks = [{ type: 'result', title: self ? '本人持仓（金额不掩码）' : '客户持仓（金额已掩码）', rows }]
    return ok(baseData(payload, 'holdings_query', '已查询持仓，金额按权限展示。', blocks))
  }
  const hits = knowledgeDocs.filter((d) => q.includes(d.title?.slice(0, 4)) || q.includes(d.collection))
  if (!hits.length) {
    const msg = '未检索到相关资料，请调整问题或联系人工客服。'
    return fail(1002, msg, baseData(payload, 'clarify', msg, [{ type: 'text', content: msg }]))
  }
  const blocks = [{ type: 'result', title: '知识检索结果', rows: hits.slice(0, 3).map((d) => [d.title, d.collection, maskText(d.content || '').slice(0, 60)]) }]
  return ok(baseData(payload, 'knowledge_query', `检索到 ${hits.length} 份资料。`, blocks))
}

// ---------- 投顾 Agent ----------
function advisorChat(payload, q) {
  const c = customerById(payload?.customer_id || 'A')
  if (!c) return fail(404, '请先完成风险测评')
  const ranked = products
    .map((p) => ({ p, check: checkSuitability(c, p, { operation: 'recommend' }) }))
    .filter((x) => x.check.code === 200)
    .slice(0, 5)
  const blocks = [{
    type: 'result', title: `基于 ${c.formalCode} 的适当性推荐`,
    rows: ranked.map((x) => [x.p.name, x.p.risk, x.p.return, x.check.reason]),
  }]
  return ok(baseData(payload, 'recommend', `按 ${c.formalCode} 适当性矩阵过滤后推荐 ${ranked.length} 只产品。`, blocks))
}

// ---------- 数据分析 Agent ----------
function analystChat(payload, q) {
  const sql = String(q.match(/SELECT[\s\S]+/i)?.[0] || 'SELECT * FROM fin_holdings LIMIT 100;')
  const check = validateSql(sql)
  if (!check.ok) return fail(403, '不允许执行该操作', baseData(payload, 'nl2sql', '不允许执行该操作。', [{ type: 'danger', content: '【403】不允许执行该操作。' }]))
  const result = buildSqlResult('holdings', { customerId: payload?.customer_id || 'A' })
  const blocks = [
    { type: 'text', content: `已生成只读 SQL：${result.sql}` },
    { type: 'result', title: '查询结果（前 10 行送入 LLM）', rows: result.rows.slice(0, 10) },
  ]
  return ok(baseData(payload, 'nl2sql', result.interpretation, blocks))
}

// ---------- 风控 Agent ----------
function riskChat(payload, q) {
  const hits = q.match(/RW-\d{3}/g) || ['RW-001']
  const g = gradeAlert(hits, /历史|再次|重复/.test(q))
  const blocks = [{
    type: 'result', title: `模拟监测：命中 ${hits.length} 条规则`,
    rows: [
      ['命中规则', hits.join('、')],
      ['分级', g.label],
      ['依据', `条数 ${g.hits} · 30 天同类历史 ${g.hasHistory30d ? '有' : '无'} · 规则版本 ${g.ruleVersion}`],
    ],
  }]
  return ok(baseData(payload, 'risk_monitor', `模拟监测完成，线索分级为${g.label}。`, blocks))
}

export function mockChat(payload = {}) {
  const q = String(payload?.message || '').toLowerCase()
  const agent = payload?.agent_type || 'customer'
  if (agent === 'operator') return operatorChat(payload, q)
  if (agent === 'advisor') return advisorChat(payload, q)
  if (agent === 'analyst') return analystChat(payload, q)
  if (agent === 'risk') return riskChat(payload, q)
  return customerChat(payload, q)
}
