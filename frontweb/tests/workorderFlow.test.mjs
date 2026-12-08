// 工单流转规则（src/data/workorderFlow.js）测试：
// 1. 操作可见性按"状态 + 我是谁"判定（管理员/处理人/提交人三分支）
// 2. 业务留痕工单永不出现人工操作
// 3. 待办判定 = 至少一个可用操作（管理员待分派天然进待办）
// 4. 校验与请求体组装（分派必须填员工 ID、驳回/补充材料必须填备注）
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  WO_ACTIONS, visibleWoActions, isWoTodo, validateWoAction, buildWoActionPayload, woSummary,
} from '../src/data/workorderFlow.js'

const order = (over = {}) => ({
  id: 1, order_type: '投诉建议', status: '待处理',
  submitter_id: 11, handler_id: null, ...over,
})

test('规则表与 API 2.9 一致：7 条迁移', () => {
  assert.equal(WO_ACTIONS.length, 7)
  assert.deepEqual(WO_ACTIONS.map((a) => a.action), ['assign', 'submit', 'request_info', 'approve', 'reject', 'send_back', 'resubmit'])
})

test('待处理：管理员可分派，处理人和提交人无可操作', () => {
  const o = order()
  assert.deepEqual(visibleWoActions(o, { role: 'admin', userId: 99 }).map((a) => a.action), ['assign'])
  assert.deepEqual(visibleWoActions(o, { role: 'advisor', userId: 11 }), [])
  assert.deepEqual(visibleWoActions(o, { role: 'advisor', userId: 22 }), [])
})

test('处理中：仅当前处理人可提交审核/补充材料，管理员反而不能操作', () => {
  const o = order({ status: '处理中', handler_id: 22 })
  assert.deepEqual(visibleWoActions(o, { role: 'advisor', userId: 22 }).map((a) => a.action), ['submit', 'request_info'])
  assert.deepEqual(visibleWoActions(o, { role: 'admin', userId: 99 }), [])
  assert.deepEqual(visibleWoActions(o, { role: 'advisor', userId: 33 }), [])
})

test('待审核：管理员可审批/驳回/退回，处理人等待结果', () => {
  const o = order({ status: '待审核', handler_id: 22 })
  assert.deepEqual(visibleWoActions(o, { role: 'admin', userId: 99 }).map((a) => a.action), ['approve', 'reject', 'send_back'])
  assert.deepEqual(visibleWoActions(o, { role: 'advisor', userId: 22 }), [])
})

test('已驳回：仅提交人可重新提交', () => {
  const o = order({ status: '已驳回' })
  assert.deepEqual(visibleWoActions(o, { role: 'customer', userId: 11 }).map((a) => a.action), ['resubmit'])
  assert.deepEqual(visibleWoActions(o, { role: 'admin', userId: 99 }), [])
})

test('已驳回（OQ-54）：客户本人对名下工单可重新提交，即使提交人是员工', () => {
  // 生产主路径：员工代录的工单被驳回，客户本人（customer_id 命中）可重提
  const o = order({ status: '已驳回', submitter_id: 55, customer_id: 11 })
  assert.deepEqual(visibleWoActions(o, { role: 'customer', userId: 11 }).map((a) => a.action), ['resubmit'])
  // 非名下客户不可；员工即使角色带 customer_id 字段命中也不放行（仅客户角色走 customer_id 口径）
  assert.deepEqual(visibleWoActions(o, { role: 'customer', userId: 22 }), [])
  assert.deepEqual(visibleWoActions(o, { role: 'advisor', userId: 11 }), [])
  // 提交人员工本人仍可重提（submitter 语义保留）
  assert.deepEqual(visibleWoActions(o, { role: 'manager', userId: 55 }).map((a) => a.action), ['resubmit'])
})

test('业务留痕工单（申购/赎回/转账/信息变更）任何角色都无人工操作', () => {
  for (const t of ['产品申购', '产品赎回', '资金转账', '信息变更']) {
    const o = order({ order_type: t, status: '待处理' })
    assert.deepEqual(visibleWoActions(o, { role: 'admin', userId: 99 }), [], t)
  }
})

test('待办判定：管理员待分派/待审批、处理人处理中、提交人已驳回', () => {
  const admin = { role: 'admin', userId: 99 }
  assert.ok(isWoTodo(order(), admin), '待处理 → 管理员待办')
  assert.ok(isWoTodo(order({ status: '待审核' }), admin), '待审核 → 管理员待办')
  assert.ok(!isWoTodo(order({ status: '已完成' }), admin), '已完成不是待办')

  const handler = { role: 'advisor', userId: 22 }
  assert.ok(isWoTodo(order({ status: '处理中', handler_id: 22 }), handler))
  assert.ok(!isWoTodo(order({ status: '处理中', handler_id: 33 }), handler), '他人处理中不算我的待办')

  const submitter = { role: 'customer', userId: 11 }
  assert.ok(isWoTodo(order({ status: '已驳回' }), submitter))
})

test('校验：分派必须填员工 ID，驳回/补充材料必须填备注', () => {
  const assign = WO_ACTIONS.find((a) => a.action === 'assign')
  assert.ok(validateWoAction(assign, { handlerInput: '', note: '' }))
  assert.ok(validateWoAction(assign, { handlerInput: 'abc', note: '' }))
  assert.equal(validateWoAction(assign, { handlerInput: '22', note: '' }), '')

  const reject = WO_ACTIONS.find((a) => a.action === 'reject')
  assert.ok(validateWoAction(reject, { note: '  ' }))
  assert.equal(validateWoAction(reject, { note: '材料不齐' }), '')

  const submit = WO_ACTIONS.find((a) => a.action === 'submit')
  assert.equal(validateWoAction(submit, { note: '' }), '')
})

test('请求体组装：needHandler 带 handler_id，备注去空白', () => {
  const assign = WO_ACTIONS.find((a) => a.action === 'assign')
  assert.deepEqual(buildWoActionPayload(assign, { handlerInput: '22', note: '  备注 ' }), { action: 'assign', handler_id: 22, note: '备注' })

  const approve = WO_ACTIONS.find((a) => a.action === 'approve')
  assert.deepEqual(buildWoActionPayload(approve, { note: '' }), { action: 'approve' })
})

test('摘要提取：优先 description，截断 80 字', () => {
  assert.equal(woSummary({ description: '客户投诉赎回未到账' }), '客户投诉赎回未到账')
  assert.equal(woSummary({ content: 'x' }), 'x')
  assert.equal(woSummary({}), '')
  assert.equal(woSummary(null), '')
  assert.equal(woSummary({ description: 'a'.repeat(100) }).length, 80)
})
