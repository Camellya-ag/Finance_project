// 工单状态机（API 接口设计 §2.9）：7 条合法迁移，角色受限

export const WORK_ORDER_TRANSITIONS = [
  { action: 'assign', from: '待处理', to: '处理中', label: '分派', roles: ['admin'], node: '初审' },
  { action: 'submit', from: '处理中', to: '待审核', label: '提交审核', roles: ['admin', 'risk'], currentHandlerOnly: true, node: '复核' },
  { action: 'request_info', from: '处理中', to: '处理中', label: '补充材料', roles: ['admin', 'risk'], currentHandlerOnly: true, node: '不变' },
  { action: 'approve', from: '待审核', to: '已完成', label: '审核通过', roles: ['admin'], node: '完成' },
  { action: 'reject', from: '待审核', to: '已驳回', label: '驳回', roles: ['admin'], node: '不变' },
  { action: 'send_back', from: '待审核', to: '处理中', label: '退回处理', roles: ['admin'], node: '初审' },
  { action: 'resubmit', from: '已驳回', to: '待处理', label: '重新提交', roles: ['manager', 'advisor'], submitterOnly: true, node: '初审' },
]

export const WORK_ORDER_STATUS = ['待处理', '处理中', '待审核', '已完成', '已驳回']

export const MANUAL_ORDER_TYPES = ['投诉建议', '风评重做']

export function availableActions(order, role, userName) {
  if (!order) return []
  if (order.systemClosed) return []
  return WORK_ORDER_TRANSITIONS.filter((t) => {
    if (t.from !== order.status) return false
    if (!t.roles.includes(role)) return false
    if (t.currentHandlerOnly && order.handler !== userName) return false
    if (t.submitterOnly && order.submitter && order.submitter !== userName) return false
    return true
  })
}

// 返回 { ok, order?, code, message }，非法迁移返回 400 且状态不变
export function transitionOrder(order, action, role, userName, note = '') {
  const rule = WORK_ORDER_TRANSITIONS.find((t) => t.action === action)
  if (!rule || rule.from !== order.status) {
    return { ok: false, code: 400, message: `非法状态流转：${order.status} 不支持 ${action}` }
  }
  if (!rule.roles.includes(role)) {
    return { ok: false, code: 403, message: `当前角色无权执行 ${action}` }
  }
  if (rule.currentHandlerOnly && order.handler !== userName) {
    return { ok: false, code: 403, message: '仅当前处理人可提交或补充材料' }
  }
  if (rule.submitterOnly && order.submitter && order.submitter !== userName) {
    return { ok: false, code: 403, message: '仅提交人可重新提交' }
  }
  if (order.systemClosed) {
    return { ok: false, code: 400, message: '业务留痕工单由系统关闭，不支持人工流转' }
  }
  const updated = {
    ...order,
    status: rule.to,
    handler: action === 'assign' ? userName : order.handler,
    flow_log: [
      ...(order.flow_log || []),
      { time: new Date().toLocaleString('zh-CN', { hour12: false }).replace(/\//g, '-'), from: order.status, to: rule.to, action, role, user: userName, note },
    ],
  }
  return { ok: true, code: 200, order: updated, message: `${order.id}：${order.status} → ${rule.to}，已写入 flow_log` }
}
