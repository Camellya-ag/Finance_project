// Mock 后端实现：函数签名与返回结构与真实接口一致（{code, message, data, trace_id}）。
// 业务判断（适当性、预警分级、工单状态机、SQL 校验、脱敏）只在这里做，页面不再引用 utils。
// 数据可就地修改，模拟后端持久化（预警处置、工单流转、知识库删除）。

import {
  customers, customerById, products, productByCode, initialAlerts, workOrders,
  knowledgeDocs, questionnaire, PROFILE_DIMENSIONS, graphForCustomer,
  buildSqlResult, eventFeed, suspiciousRecords, findCustomerByToken,
  findCustomerByPhoneSuffix, resolveCustomerFromText, RAG_THRESHOLDS,
  CONFIRM_THRESHOLDS, CONFIRM_TTL_MS, FUSION_WEIGHTS,
} from '../../data/mock.js'
import { authenticate } from '../../data/auth.js'
import { checkSuitability, scoreToRisk, conservativeLevel } from '../../utils/suitability.js'
import { gradeAlert, AML_RULES, RULE_MAP } from '../../utils/risk.js'
import { availableActions, transitionOrder, WORK_ORDER_STATUS } from '../../utils/workorder.js'
import { validateSql } from '../../utils/sql.js'
import { maskName, maskPhone, maskIdCard, maskBankCard, maskText } from '../../utils/masking.js'
import { today, requestId, traceId, nextSerial, addOneYear } from '../../utils/common.js'

const ok = (data, message = 'success') => ({ code: 200, message, data, trace_id: traceId() })
const fail = (code, message, data = null) => ({ code, message, data, trace_id: traceId() })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// 可变服务端状态（模拟持久化）
const state = {
  alerts: structuredClone(initialAlerts),
  workorders: structuredClone(workOrders),
  docs: structuredClone(knowledgeDocs),
  assessments: {},
  transactions: new Map(),
  idempotency: new Map(),
  confirmations: new Map(),
  notifications: structuredClone(eventFeed).map((e, i) => ({
    id: `N${i + 1}`, type: e.event, title: e.event, detail: e.detail,
    create_time: `2026-12-04T${e.time}+08:00`, read: false,
  })),
}

function currentUser() {
  // Mock 模式不强制校验 Token；演示身份来自最近一次登录的账号，由页面在 context 里传入。
  return null
}

function pageSlice(items, query = {}) {
  const page = Math.max(1, Number(query.page) || 1)
  const pageSize = Math.min(100, Math.max(1, Number(query.page_size) || 20))
  const start = (page - 1) * pageSize
  return { items: items.slice(start, start + pageSize), total: items.length, page, page_size: pageSize }
}

// ---------- 服务端脱敏视图（前端拿不到明文） ----------
function maskedCustomer(c, { self = false, dialogue = false } = {}) {
  const base = {
    ...c,
    name: c.name,
    phone: maskPhone(c.phoneRaw),
    idCard: maskIdCard(c.idCardRaw),
    bankCard: maskBankCard(c.bankCardRaw),
    amount_masked: !self,
  }
  if (dialogue) base.name = maskName(c.name)
  // 不把明文下发
  delete base.phoneRaw
  delete base.idCardRaw
  delete base.bankCardRaw
  return base
}

// ---------- 接口实现 ----------
async function handleLogin(body) {
  const res = await authenticate(String(body?.username || ''), String(body?.password || ''))
  if (res.code !== 200) return res
  return ok({
    access_token: res.data.token,
    token_type: 'Bearer',
    expires_in: 86400,
    user: res.data.user,
  }, res.message)
}

function handleProfileList() {
  return ok(pageSlice(customers.map((c) => maskedCustomer(c))))
}

function handleProfileDetail(id, query) {
  const c = customerById(id)
  if (!c) return fail(404, '客户不存在')
  return ok(maskedCustomer(c, {
    self: query?.self === 'true',
    dialogue: query?.dialogue === 'true',
  }))
}

function handleQuestionnaire() {
  return ok({
    questionnaire_version: 'v1',
    questions: questionnaire.map((q) => ({
      id: q.id,
      q: q.q,
      title: q.q,
      dim: q.dim,
      dimension: q.dim,
      options: q.options.map(([text, score]) => ({ text, score })),
    })),
  })
}

function handleAssessment(customerId, body) {
  const answers = body?.answers
  const list = Array.isArray(answers) ? answers : Object.entries(answers || {}).map(([q, a]) => ({ q: Number(q), a }))
  if (list.length !== 16 || list.some((x) => !x.a || !'ABCD'.includes(String(x.a).toUpperCase()))) {
    return fail(400, '问卷未答满 16 题或选项非法', { errors: [{ field: 'answers', msg: '需答满 16 题，选项 A–D' }] })
  }
  const rid = body?.request_id || requestId()
  if (state.assessments[`${rid}`]) return ok(state.assessments[rid], '重复提交返回首次结果')
  const raw = list.reduce((s, x) => s + ({ A: 1, B: 2, C: 3, D: 4 }[String(x.a).toUpperCase()] || 1), 0)
  const score = Math.round((raw - 16) / 48 * 100)
  const questionnaire = scoreToRisk(score)
  const existing = customerById(customerId)
  const profileScore = existing?.profileScore || 0
  const profileCode = existing?.profileCode || conservativeLevel(questionnaire.code, 'C5')
  const formalCode = conservativeLevel(questionnaire.code, profileCode)
  const result = {
    assessment_id: nextSerial('ASM'),
    customer_id: customerId,
    request_id: rid,
    total_score: score,
    risk_level: questionnaire.name,
    risk_level_code: questionnaire.code,
    formal_risk_level_code: formalCode,
    valid_until: addOneYear(),
    need_manual_review: questionnaire.code !== profileCode,
    profile_score: profileScore,
    profile_code: profileCode,
    questionnaire_version: body?.questionnaire_version || 'v1',
  }
  state.assessments[rid] = result
  return ok(result)
}

function handleSuitability(body) {
  const c = customerById(body?.customer_id)
  const p = productByCode(body?.product_id) || products.find((x) => x.code === body?.product_id || x.id === body?.product_id)
  const check = checkSuitability(c, p, { operation: body?.operation || 'purchase' })
  if (check.code === 404) return fail(404, '客户或产品不存在')
  const data = {
    is_suitable: check.is_suitable,
    risk_level_match: {
      customer_level: check.formal_code,
      max_allowed: (check.formal_code && { C1: 'R1', C2: 'R2', C3: 'R3', C4: 'R4', C5: 'R5' }[check.formal_code]) || '',
      product_level: p?.risk || '',
    },
    need_disclosure: check.need_disclosure,
    reason_code: check.reason_code,
    need_manual_review: check.need_manual_review,
    formal_code: check.formal_code,
    rule_version: check.rule_version,
    reason: check.reason,
  }
  return check.code === 200 ? ok(data) : fail(1005, check.reason, data)
}

function handleProducts(query) {
  let list = products
  if (query?.risk) list = list.filter((p) => p.risk === query.risk)
  if (query?.type) list = list.filter((p) => p.type === query.type)
  if (query?.keyword) list = list.filter((p) => p.name.includes(query.keyword))
  return ok(pageSlice(list, query))
}

function handleRecommend(body) {
  const c = customerById(body?.customer_id)
  if (!c) return fail(404, '客户不存在')
  const count = Math.max(1, Math.min(10, Number(body?.count) || 5))
  const ranked = products
    .map((p) => ({ p, check: checkSuitability(c, p, { operation: 'recommend' }) }))
    .filter((x) => x.check.code === 200)
    .sort((a, b) => ({ R1: 1, R2: 2, R3: 3, R4: 4, R5: 5 }[a.p.risk] - { R1: 1, R2: 2, R3: 3, R4: 4, R5: 5 }[b.p.risk]))
    .slice(0, count)
    .map((x) => ({ ...x.p, reason: `${c.formalCode} 允许 ${x.p.risk}，符合适当性矩阵`, rule_version: x.check.rule_version }))
  return ok({ customer_id: body.customer_id, items: ranked })
}

function handleOperation(kind, body, idempotencyKey) {
  if (!idempotencyKey) return fail(400, '缺少 Idempotency-Key 请求头')
  if (state.idempotency.has(idempotencyKey)) {
    return ok(state.idempotency.get(idempotencyKey), '重复提交返回首次结果')
  }
  const c = customerById(body?.customer_id)
  if (!c) return fail(404, '客户不存在')
  const p = kind === 'transfer' ? { code: 'TRANSFER', name: '客户资金划转', risk: 'R1' } : productByCode(body?.product_id)
  if (!p) return fail(404, '产品不存在')
  const check = checkSuitability(c, p, { operation: kind })
  if (check.code !== 200) return fail(1005, check.reason, { reason_code: check.reason_code })
  const amount = String(body?.amount ?? '0')
  if (!(Number(amount) > 0)) return fail(400, '金额必须大于 0', { errors: [{ field: 'amount', msg: '必须大于 0' }] })
  const serial = nextSerial('TXN')
  const result = {
    transaction_no: serial,
    customer_id: body.customer_id,
    product_id: p.code,
    amount,
    status: 'accepted',
    work_order: `WO${today().replace(/-/g, '')}${serial.slice(-4)}`,
    counterparty: body?.counterparty || null,
  }
  state.idempotency.set(idempotencyKey, result)
  state.transactions.set(serial, result)
  return ok(result, '操作已受理')
}

function handleKnowledgeList() {
  const items = state.docs.map((d) => ({ ...d, version_count: state.docs.filter((x) => x.doc_id === d.doc_id).length }))
  const collections = [...new Set(state.docs.map((d) => d.collection))].map((name) => ({
    name,
    count: state.docs.filter((d) => d.collection === name).length,
  }))
  return ok({ items, collections, total: items.length })
}

function handleKnowledgeSearch(body) {
  const q = String(body?.query || '').trim()
  if (!q) return fail(400, '检索词不能为空')
  const all = state.docs.map((d) => ({
    id: d.id, title: d.title, collection: d.collection, content: maskText(d.content || ''),
    score: Number((0.92 - Math.abs(q.length - (d.title?.length || 0)) * 0.01).toFixed(2)),
  }))
  const threshold = RAG_THRESHOLDS[body?.collection] || RAG_THRESHOLDS.faq
  const results = all.filter((x) => x.score >= threshold).slice(0, body?.top_k || 5)
  if (!results.length) return fail(1002, '知识库检索无结果', { results: [], reply: '未检索到相关资料，请调整问题。' })
  return ok({ results, query: q })
}

function handleRiskAlerts(query) {
  let list = state.alerts
  if (query?.level) list = list.filter((a) => a.level === query.level)
  if (query?.status) list = list.filter((a) => a.status === query.status)
  return ok(pageSlice(list, query))
}

function handleRiskHandle(id, body) {
  const a = state.alerts.find((x) => x.id === id)
  if (!a) return fail(404, '预警不存在')
  const action = body?.action
  if (!['start', 'confirm', 'dismiss', 'report'].includes(action)) return fail(400, '非法处置动作')
  const map = { start: 'processing', confirm: 'confirmed', dismiss: 'excluded', report: 'confirmed' }
  if (a.status === 'excluded' && action !== 'report') return fail(400, '已排除的预警不能再流转')
  a.status = map[action]
  a.handleResult = body?.handle_result || ''
  if (action === 'report') a.reportStatus = '模拟报送'
  return ok({ ...a, level: gradeAlert(a.rules.map((r) => r.id), a.hasHistory30d).key }, '处置成功')
}

function handleWorkOrders(query) {
  let list = state.workorders
  if (query?.status) list = list.filter((o) => o.status === query.status)
  if (query?.role) list = list.filter((o) => o.handler === query.role || o.submitter === query.role)
  return ok(pageSlice(list, query))
}

function handleWorkOrderUpdate(id, body) {
  const o = state.workorders.find((x) => x.id === id)
  if (!o) return fail(404, '工单不存在')
  const actions = availableActions(o, body?.role || 'admin', body?.handler || '')
  if (!actions.some((a) => a.key === body?.action)) return fail(400, '非法的状态流转')
  const next = transitionOrder(o, body.action, body.role || 'admin', body.handler || 'system', body.note || '')
  Object.assign(o, next)
  return ok(o, '流转成功')
}

function handleSql(body) {
  const sql = String(body?.sql || '')
  const check = validateSql(sql)
  if (!check.ok) return fail(403, '不允许执行该操作', { reason: check.reason })
  return ok(buildSqlResult(body?.intent || 'holdings', { customerId: body?.customer_id || 'A' }))
}

function handleGraphStats() {
  return ok({ node_count: 128, edge_count: 246, layer_count: 4, rule_version: '2024-001' })
}

export async function mockRequest(path, options = {}) {
  const { method = 'GET', body = {}, query = {}, idempotencyKey } = options
  const p = path.replace(/^\/api/, '')
  await sleep(40)

  if (p === '/health') return ok({ status: 'ok', components: { mysql: 'up', redis: 'up', milvus: 'up', neo4j: 'up', minio: 'up' } })
  if (p === '/auth/login' && method === 'POST') return handleLogin(body)

  // 对话统一入口：复杂 Agent 逻辑见 mock/chat.js，这里返回结构化 data
  if (p === '/chat' && method === 'POST') {
    const { mockChat } = await import('./chat.js')
    return mockChat(body)
  }
  if (p === '/chat/stream' && method === 'POST') return fail(400, '流式接口请用 chatStream()')
  let m = p.match(/^\/chat\/session\/([^/]+)\/history$/)
  if (m) return ok({ items: [], session_id: decodeURIComponent(m[1]) })

  if (p === '/knowledge/list') return handleKnowledgeList()
  if (p === '/knowledge/search' && method === 'POST') return handleKnowledgeSearch(body)
  if (p === '/knowledge/upload' && method === 'POST') {
    const doc = {
      id: `KD${String(state.docs.length + 1).padStart(3, '0')}`,
      doc_id: `DOC-${Date.now()}`, title: body?.title || '未命名文档',
      collection: body?.collection || 'FAQ', version: 'v1.0', status: '有效',
      content: '', scope: '全部',
    }
    state.docs.push(doc)
    return ok(doc, '上传成功')
  }
  m = p.match(/^\/knowledge\/([^/]+)$/)
  if (m && method === 'DELETE') {
    const id = decodeURIComponent(m[1])
    state.docs = state.docs.filter((d) => d.id !== id)
    return ok({ id }, '已删除')
  }

  if (p === '/profile/create' && method === 'POST') return ok({ customer_id: body?.customer_id, profile_version: 1, extracted_tags: [] })
  if ((p === '/profile' || p === '/customer/list') && method === 'GET') return handleProfileList()
  m = p.match(/^\/profile\/([^/]+)\/assessment\/history$/)
  if (m) return ok({ items: Object.values(state.assessments).filter((a) => a.customer_id === decodeURIComponent(m[1])) })
  m = p.match(/^\/profile\/([^/]+)\/assessment$/)
  if (m && method === 'POST') return handleAssessment(decodeURIComponent(m[1]), body)
  m = p.match(/^\/profile\/([^/]+)$/)
  if (m) {
    const id = decodeURIComponent(m[1])
    if (method === 'PUT') return ok({ customer_id: id, profile_version: 2, applied: [], rejected: [], conflicts: [] })
    return handleProfileDetail(id, query)
  }

  if (p === '/risk/questionnaire') return handleQuestionnaire()
  if (p === '/risk/suitability-check' && method === 'POST') return handleSuitability(body)
  if (p === '/risk/monitor' && method === 'POST') {
    const hits = body?.rule_ids || []
    return ok({ alert_id: `ALT${Date.now()}`, level: gradeAlert(hits, Boolean(body?.has_history_30d)).key, hits })
  }
  if (p === '/risk/alerts') return handleRiskAlerts(query)
  m = p.match(/^\/risk\/alert\/([^/]+)\/handle$/)
  if (m && method === 'PUT') return handleRiskHandle(decodeURIComponent(m[1]), body)
  m = p.match(/^\/risk\/alert\/([^/]+)$/)
  if (m) {
    const a = state.alerts.find((x) => x.id === decodeURIComponent(m[1]))
    return a ? ok(a) : fail(404, '预警不存在')
  }

  if (p === '/product/list') return handleProducts(query)
  if (p === '/product/recommend' && method === 'POST') return handleRecommend(body)
  m = p.match(/^\/product\/([^/]+)$/)
  if (m) {
    const prod = productByCode(decodeURIComponent(m[1]))
    return prod ? ok(prod) : fail(404, '产品不存在')
  }

  m = p.match(/^\/operation\/(purchase|redeem|transfer)$/)
  if (m && method === 'POST') return handleOperation(m[1], body, idempotencyKey)
  if (p === '/operation/contact' && method === 'PUT') return ok({ ...body, updated: true })
  if (p === '/operation/confirm' && method === 'POST') {
    const rec = state.confirmations.get(body?.confirm_token)
    if (!rec) return fail(400, '确认令牌无效或已使用')
    if (Date.now() > rec.expiresAt) return fail(400, '确认已超时（5 分钟），请重新发起')
    if (body?.operator && rec.operator !== body.operator) return fail(403, '换人确认无效，请由原经办人重新发起')
    state.confirmations.delete(body.confirm_token)
    state.transactions.set(rec.transaction_no, { ...rec, status: 'accepted' })
    return ok({ confirmed: true, transaction_no: rec.transaction_no }, '二次确认通过')
  }
  m = p.match(/^\/operation\/transaction\/([^/]+)$/)
  if (m) {
    const t = state.transactions.get(decodeURIComponent(m[1]))
    return t ? ok(t) : fail(404, '交易不存在')
  }

  if (p === '/workorder' && method === 'POST') {
    const order = {
      id: `WO${today().replace(/-/g, '')}${String(state.workorders.length + 1).padStart(3, '0')}`,
      ...body, status: '待处理', created: new Date().toISOString(), flow_log: [],
    }
    state.workorders.push(order)
    return ok(order, '工单已创建')
  }
  if (p === '/workorder/list') return handleWorkOrders(query)
  m = p.match(/^\/workorder\/([^/]+)$/)
  if (m && method === 'PUT') return handleWorkOrderUpdate(decodeURIComponent(m[1]), body)

  if (p === '/graph/stats') return handleGraphStats()
  m = p.match(/^\/graph\/visualization\/([^/]+)$/)
  if (m) {
    const id = decodeURIComponent(m[1])
    if (!customerById(id)) return fail(404, '客户不存在')
    const g = graphForCustomer(id)
    return ok({ ...g, customer_id: id })
  }
  if (p === '/admin/recalculate-confidence' && method === 'POST') return ok({ recalculated: state.docs.length })

  if (p === '/notifications') return ok({ items: state.notifications.slice(0, 100) })

  if (p === '/analyst/sql' && method === 'POST') return handleSql(body)

  return fail(404, `接口不存在：${method} ${path}`)
}

/** Mock SSE：按文档事件格式逐段回调，至少 2 个 delta，最后 [DONE] */
export async function mockChatStream(payload, onEvent, signal) {
  const { mockChat } = await import('./chat.js')
  const res = await mockChat(payload)
  const data = res.data || {}
  onEvent({ event: 'meta', data: { session_id: data.session_id, turn_no: data.turn_no || 1, intent: data.intent, confidence: data.confidence } })
  const reply = String(data.reply || res.message || '')
  if (res.code !== 200 && res.code !== 1001 && res.code !== 1002) {
    onEvent({ event: 'error', data: { code: res.code, message: res.message } })
  } else {
    const parts = reply.match(/[^。！？\n]+[。！？\n]?/g) || [reply || '暂无内容']
    for (const text of parts.length >= 2 ? parts : [parts[0], '']) {
      if (signal?.aborted) return res
      await sleep(90)
      onEvent({ event: 'delta', data: { text } })
    }
  }
  onEvent({ event: 'final', data: {
    source_references: data.source_references || [],
    pending_confirm: data.pending_confirm || null,
    degraded: data.degraded || [],
    display_blocks: data.display_blocks || [],
  } })
  onEvent({ event: 'done', data: null })
  return res
}

export const mockState = state
