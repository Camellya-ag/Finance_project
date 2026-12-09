// 常见问题动态生成（src/data/agentFaq.js）的角色矩阵测试：
// 1. 无权限的意图不出现在该角色的分组里（申购对经/风、转账对顾/风、处置对管理员）
// 2. 有权限的意图类别至少有一个示例问题（种类要全）
// 3. 每个角色每组 Agent 都有"越权与越界测试"组且 tone='danger'
// 4. 问题条目是 { q, tech } 结构，tech 非空（技术点短句），分组带 icon 字符串名
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildFaqGroups } from '../src/data/agentFaq.js'

function allQuestions(groups) {
  return groups.filter((g) => g.tone !== 'danger').flatMap((g) => g.questions.map((item) => item.q)).join('\n')
}
function dangerQuestions(groups) {
  return groups.filter((g) => g.tone === 'danger').flatMap((g) => g.questions.map((item) => item.q)).join('\n')
}
function assertDangerGroup(groups, label) {
  const danger = groups.filter((g) => g.tone === 'danger')
  assert.equal(danger.length, 1, `${label}：应有且仅有一个 danger 分组`)
  assert.equal(danger[0].title, '越权与越界测试', `${label}：danger 分组标题`)
  assert.ok(danger[0].questions.length >= 3, `${label}：越权测试至少 3 条`)
  for (const g of groups) {
    assert.ok(g.questions.length > 0, `${label}：分组不为空`)
    assert.equal(typeof g.icon, 'string', `${label}：分组带 icon 字符串名`)
    for (const item of g.questions) {
      assert.equal(typeof item.q, 'string', `${label}：问题是 { q, tech } 结构`)
      assert.ok(item.tech && item.tech.length >= 4, `${label}：技术点短句非空（${item.q.slice(0, 12)}）`)
    }
  }
}

test('客服：客户有本人持仓/进度组，analyst 没有数据查询组', () => {
  const customer = buildFaqGroups('customer', 'customer')
  assertDangerGroup(customer, '客服-客户')
  assert.match(allQuestions(customer), /查询我的持仓和交易进度/)

  const advisor = buildFaqGroups('customer', 'advisor')
  assert.match(allQuestions(advisor), /当前咨询客户的持仓/, '员工走"当前咨询客户"代查口径')

  const analyst = buildFaqGroups('customer', 'analyst')
  assertDangerGroup(analyst, '客服-analyst')
  assert.ok(!allQuestions(analyst).includes('持仓'), 'analyst 没有 profile.view，不出现持仓示例')
  assert.ok(allQuestions(analyst).includes('申购后多久确认'), 'analyst 仍有知识问答')
})

test('投顾：4 类意图全覆盖，越权组存在', () => {
  const groups = buildFaqGroups('advisor', 'advisor')
  assertDangerGroup(groups, '投顾-顾问')
  const text = allQuestions(groups)
  assert.match(text, /推荐什么产品/, '产品推荐')
  assert.match(text, /分析.*持仓/, '持仓分析')
  assert.match(text, /资产配置/, '资产配置')
  assert.match(text, /共同持仓/, '对比分析')
})

test('业务操作：顾有申购/赎回/风评重做/产品查询/工单查询，不出现转账/信息更新/投诉', () => {
  const groups = buildFaqGroups('operator', 'advisor')
  assertDangerGroup(groups, '业务-顾问')
  const text = allQuestions(groups)
  assert.match(text, /申购XX稳健增利/, '申购')
  assert.match(text, /赎回/, '赎回')
  assert.match(text, /风评重做/, '风评重做')
  assert.match(text, /起投金额/, '产品查询')
  assert.match(text, /待办工单/, '工单查询')
  assert.ok(!text.includes('转账'), '顾问没有转账示例')
  assert.ok(!text.includes('更新手机号'), '顾问没有信息更新示例')
  assert.ok(!text.includes('投诉'), '顾问没有投诉工单示例')
  const danger = dangerQuestions(groups)
  assert.match(danger, /转账/, '转账对顾问是越权测试')
  assert.match(danger, /投诉/, '投诉工单对顾问是越权测试')
})

test('业务操作：客户经理有转账/信息更新/投诉/工单查询，不出现申购/赎回/风评重做/产品查询', () => {
  const groups = buildFaqGroups('operator', 'manager')
  assertDangerGroup(groups, '业务-经理')
  const text = allQuestions(groups)
  assert.match(text, /转账/, '转账')
  assert.match(text, /更新手机号/, '信息更新')
  assert.match(text, /投诉建议工单/, '工单创建')
  assert.match(text, /待办工单/, '工单查询')
  assert.ok(!text.includes('申购'), '经理没有申购示例')
  assert.ok(!/赎回(一部分|全部)?基金份额/.test(text), '经理没有赎回操作示例（投诉话术提及赎回属正常）')
  assert.ok(!text.includes('风评重做'), '经理没有风评重做示例')
  assert.ok(!text.includes('起投金额'), '经理没有产品查询示例（借 order.purchase，只授顾）')
  const danger = dangerQuestions(groups)
  assert.match(danger, /申购/, '申购对经理是越权测试')
})

test('业务操作：风控专员只有工单查询/可疑上报，申购与产品查询在越权组', () => {
  const groups = buildFaqGroups('operator', 'risk')
  assertDangerGroup(groups, '业务-风控')
  const text = allQuestions(groups)
  assert.match(text, /可疑交易/, '可疑上报')
  assert.match(text, /待办工单/, '工单查询')
  assert.ok(!text.includes('申购'), '风控没有申购示例')
  assert.ok(!text.includes('起投金额'), '风控没有产品查询示例')
  const danger = dangerQuestions(groups)
  assert.match(danger, /申购/, '申购对风控是越权测试')
  assert.match(danger, /起投金额/, '产品查询（借 order.purchase）对风控也是越权')
})

test('风控：风控专员有处置/报送组，管理员只有查询、处置报送进越权组', () => {
  const risk = buildFaqGroups('risk', 'risk')
  assertDangerGroup(risk, '风控-专员')
  const riskText = allQuestions(risk)
  assert.match(riskText, /待处置预警/, '查询')
  assert.match(riskText, /开始处理/, '处置')
  assert.match(riskText, /上报/, '报送')

  const admin = buildFaqGroups('risk', 'admin')
  assertDangerGroup(admin, '风控-管理员')
  const adminText = allQuestions(admin)
  assert.match(adminText, /待处置预警/, '管理员仍有查询')
  assert.ok(!adminText.includes('开始处理'), '管理员没有处置示例')
  const adminDanger = dangerQuestions(admin)
  assert.match(adminDanger, /处置/, '处置对管理员是越权测试')
  assert.match(adminDanger, /上报监管/, '报送对管理员是越权测试')
})

test('数据分析：普通员工覆盖 6 类意图，analyst 只有汇总统计且不含工单', () => {
  const staff = buildFaqGroups('analyst', 'advisor')
  assertDangerGroup(staff, '数据-员工')
  const text = allQuestions(staff)
  assert.match(text, /亏损状态的持仓/, '持仓')
  assert.match(text, /交易类型的笔数/, '交易')
  assert.match(text, /多少客户/, '客户统计')
  assert.match(text, /债券基金/, '产品统计')
  assert.match(text, /工单/, '工单')

  const analyst = buildFaqGroups('analyst', 'analyst')
  assertDangerGroup(analyst, '数据-analyst')
  const agg = allQuestions(analyst)
  assert.match(agg, /合计|占比|笔数|客户数/, '汇总统计口径')
  assert.ok(!agg.includes('工单'), 'analyst 没有 v_work_order 视图')
  assert.ok(!agg.includes('明细'), 'analyst 不出现明细查询')
  assert.match(dangerQuestions(analyst), /持仓明细/, '明细查询对 analyst 是越权测试')
})

test('未知 agentType 返回空数组', () => {
  assert.deepEqual(buildFaqGroups('nonexistent', 'advisor'), [])
})
