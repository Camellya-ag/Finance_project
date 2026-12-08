// 工单流转规则（API 2.9 / FR-606）：工单中心与 Dashboard 个人待办共用，只此一处。
// 规则表、可用操作判定、待办判定、展示辅助全部是纯函数，测试在 tests/workorderFlow.test.mjs。

export const WO_STATUSES = ['待处理', '处理中', '待审核', '已完成', '已驳回']
export const WO_ORDER_TYPES = ['投诉建议', '风评重做', '产品申购', '产品赎回', '资金转账', '信息变更', '可疑交易上报']
export const WO_PRIORITIES = ['普通', '紧急', '特急']

// 业务留痕工单由系统在业务完成时自动关闭，不支持人工流转。
export const WO_TRACE_TYPES = new Set(['产品申购', '产品赎回', '资金转账', '信息变更'])

// 待办关心的状态：全部未结状态 + 已驳回（提交人需重新提交）。
export const WO_TODO_STATUSES = ['待处理', '处理中', '待审核', '已驳回']

// 7 条合法迁移（API 2.9 的表）。who：admin=仅管理员，handler=仅当前处理人，
// submitter=提交人本人，或客户本人对其名下（customer_id）工单（OQ-54：
// 员工代录的工单被驳回后，客户本人可补充材料重新提交，闭环才真实可达）。
export const WO_ACTIONS = [
  { action: 'assign', label: '分派', who: 'admin', status: '待处理', needHandler: true },
  { action: 'submit', label: '提交审核', who: 'handler', status: '处理中' },
  { action: 'request_info', label: '补充材料', who: 'handler', status: '处理中', needNote: true },
  { action: 'approve', label: '审核通过', who: 'admin', status: '待审核' },
  { action: 'reject', label: '驳回', who: 'admin', status: '待审核', danger: true, needNote: true },
  { action: 'send_back', label: '退回处理', who: 'admin', status: '待审核' },
  { action: 'resubmit', label: '重新提交', who: 'submitter', status: '已驳回' },
]

export const WO_FLOW_ACTION_LABELS = {
  create: '创建', assign: '分派', submit: '提交审核', request_info: '补充材料',
  approve: '审核通过', reject: '驳回', send_back: '退回处理', resubmit: '重新提交',
}

// 某用户对一张工单当前可用的操作列表。
// 只看"当前状态 + 我是不是管理员/处理人/提交人"；权限最终仍由后端判定（403/400 如实提示）。
export function visibleWoActions(order, { role, userId }) {
  if (!order || WO_TRACE_TYPES.has(order.order_type)) return []
  return WO_ACTIONS.filter((a) => {
    if (a.status !== order.status) return false
    if (a.who === 'admin') return role === 'admin'
    if (a.who === 'handler') return order.handler_id === userId
    if (a.who === 'submitter') {
      if (order.submitter_id === userId) return true
      return role === 'customer' && order.customer_id === userId
    }
    return false
  })
}

// 待办判定：当前用户对这张工单至少有一个可用操作，即"需要我处理"。
// 管理员对"待处理"工单有分派动作，所以待分派天然进管理员的待办，无需特判。
export function isWoTodo(order, me) {
  return visibleWoActions(order, me).length > 0
}

// 操作提交前的本地校验：返回错误文案，空串表示可提交。
export function validateWoAction(rule, { handlerInput, note }) {
  if (rule.needHandler) {
    const n = Number(handlerInput)
    if (!Number.isInteger(n) || n < 1) return '分派必须先填写处理人员工 ID'
  }
  if (rule.needNote && !String(note || '').trim()) return `执行「${rule.label}」需要填写处置备注`
  return ''
}

// 组装 PUT /api/workorder/{id} 的请求体。
export function buildWoActionPayload(rule, { handlerInput, note }) {
  const payload = { action: rule.action }
  const n = Number(handlerInput)
  if (rule.needHandler && Number.isInteger(n) && n >= 1) payload.handler_id = n
  const text = String(note || '').trim()
  if (text) payload.note = text
  return payload
}

export function woStatusTone(s) {
  return s === '已完成' ? 'success' : s === '已驳回' ? 'danger' : s === '待审核' ? 'info' : s === '处理中' ? 'primary' : 'warning'
}

export function woPriorityTone(p) {
  return p === '特急' ? 'danger' : p === '紧急' ? 'warning' : 'info'
}

export function fmtWoTime(t) {
  return t ? String(t).slice(0, 19).replace('T', ' ') : '—'
}

export function fmtWoUser(id, myId, myName) {
  if (id == null) return '—'
  return id === myId ? `${myName || '我'}（#${id}）` : `员工 #${id}`
}

// biz_content 拍平成 [key, 文本] 行用于 descriptions 展示。
export function woBizRows(content) {
  if (!content || typeof content !== 'object') return []
  return Object.entries(content).map(([k, v]) => [k, typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v)])
}

// 从 biz_content 里提取一句摘要（description / content / reason 之类），没有则空串。
export function woSummary(content) {
  if (!content || typeof content !== 'object') return ''
  for (const key of ['description', 'content', 'reason', 'detail', 'note']) {
    const v = content[key]
    if (typeof v === 'string' && v.trim()) return v.trim().slice(0, 80)
  }
  return ''
}
