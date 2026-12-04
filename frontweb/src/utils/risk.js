// 反洗钱规则与预警分级（OQ-03 / OQ-05 / OQ-26 / OQ-28）

export const RULE_VERSION = 'JR-AML-RULE-2024-001 V2.1'

// RW-001 ~ RW-020 名称与自带风险等级，依据 input/用户研判规则/反洗钱可疑交易识别规则.md
export const AML_RULES = [
  { id: 'RW-001', name: '大额现金交易', risk: '中风险', threshold: '单日累计现金交易 ≥ 50,000 元或等值 10,000 美元' },
  { id: 'RW-002', name: '频繁小额交易', risk: '中高风险', threshold: '7 日内交易 ≥ 20 笔且累计 ≥ 100,000 元，单笔低于报告线' },
  { id: 'RW-003', name: '资金快进快出', risk: '中高风险', threshold: '入账后 24 小时内转出 ≥ 90%，且转出 ≥ 50,000 元' },
  { id: 'RW-004', name: '分散转入集中转出', risk: '高风险', threshold: '5 日内 ≥ 5 个来源转入且转出 ≥ 200,000 元，集中度 ≥ 80%' },
  { id: 'RW-005', name: '集中转入分散转出', risk: '高风险', threshold: '5 日内单笔转入 ≥ 100,000 元，随后 3 日向 ≥ 5 个账户分散转出' },
  { id: 'RW-006', name: '交易金额与客户身份严重不符', risk: '中高风险', threshold: '单日交易 ≥ 申报年收入 × 3 且 ≥ 100,000 元' },
  { id: 'RW-007', name: '短期内频繁开销户', risk: '中风险', threshold: '30 日内开户 ≥ 3 次或开户后 30 日内销户 ≥ 2 次' },
  { id: 'RW-008', name: '非正常时段大额交易', risk: '低风险', threshold: '0:00–6:00 单笔 ≥ 100,000 元或单日累计 ≥ 200,000 元，且近 90 天无同类记录' },
  { id: 'RW-009', name: '交易金额刻意规避报告标准', risk: '中高风险', threshold: '30 日内 ≥ 5 笔“整数减 1”金额（49,999 / 199,999 等）' },
  { id: 'RW-010', name: '关联方之间异常资金往来', risk: '中高风险', threshold: '7 日内与同一对手方双向交易 ≥ 3 次且净额 < 总额 20%' },
  { id: 'RW-011', name: '涉及高风险国家/地区的资金往来', risk: '高风险', threshold: '对手方位于 FATF 黑名单/灰名单或 OFAC 制裁国家，且金额 ≥ 10,000 元' },
  { id: 'RW-012', name: '基金产品频繁申购赎回', risk: '中风险', threshold: '30 日内同一基金申购 ≥ 3 次且赎回 ≥ 3 次，单次持有 < 7 天' },
  { id: 'RW-013', name: '政治公众人物（PEP）关联账户异常', risk: '高风险', threshold: 'PEP 或关联人且单笔 ≥ 200,000 元、新增境外对手方或交易模式变化 > 50%' },
  { id: 'RW-014', name: '非本人账户代付投资款', risk: '中高风险', threshold: '申购资金来源账户名 ≠ 投资账户名且代付 ≥ 50,000 元' },
  { id: 'RW-015', name: '身份信息变更后立即大额交易', risk: '中风险', threshold: '关键身份信息变更后 72 小时内单笔 ≥ 100,000 元' },
  { id: 'RW-016', name: '老年客户异常大额资金转出', risk: '中高风险', threshold: '年龄 ≥ 65 且单笔转出 ≥ 100,000 元或 7 日累计 ≥ 200,000 元，且超过月均 3 倍' },
  { id: 'RW-017', name: '新开户短期内大额交易', risk: '中高风险', threshold: '开户后 30 日内单笔 ≥ 200,000 元或累计 ≥ 500,000 元' },
  { id: 'RW-018', name: '多账户关联资金归集', risk: '高风险', threshold: '同一证件/手机号/设备 ≥ 3 个账户 7 日归集 ≥ 300,000 元' },
  { id: 'RW-019', name: '疑似涉赌/涉诈资金流转', risk: '高风险', threshold: '小额入金 + 大额整数出金 + 20:00–02:00 集中入金，三项同时满足' },
  { id: 'RW-020', name: '与离岸金融中心公司异常交易', risk: '中高风险', threshold: '对手方注册于 BVI/开曼等地且金额 ≥ 100,000 元，客户非专业投资机构' },
]

export const RULE_MAP = Object.fromEntries(AML_RULES.map((r) => [r.id, r]))

const HIGH_RULES = ['RW-004', 'RW-005', 'RW-011', 'RW-013', 'RW-018', 'RW-019']
const MID_HIGH_RULES = ['RW-002', 'RW-003', 'RW-006', 'RW-009', 'RW-010', 'RW-014', 'RW-016', 'RW-017', 'RW-020']

export const LEVEL = {
  blue: { key: 'blue', label: '蓝色', confidence: 0.4, tone: 'tag-blue' },
  yellow: { key: 'yellow', label: '黄色', confidence: 0.65, tone: 'tag-amber' },
  red: { key: 'red', label: '红色', confidence: 0.85, tone: 'tag-red' },
}

/**
 * 按条数与 30 天同类历史分级，再与规则自带等级就高（OQ-03 / OQ-26）。
 * @param {string[]} hits 命中的 RW 规则编号
 * @param {boolean} hasHistory30d 是否存在 30 天内同类历史
 */
export function gradeAlert(hits = [], hasHistory30d = false) {
  const unique = [...new Set(hits)]
  const n = unique.length
  // OQ-03：先判红、再判黄、最后蓝。
  // 旧实现先判「n>=2 && n<=3 → 黄」再判「n>=3 且有历史 → 红」，导致红色分支不可达。
  let level = 'blue'
  if (n >= 4 || (n >= 3 && hasHistory30d)) level = 'red'
  else if (n >= 2 || (n === 1 && hasHistory30d)) level = 'yellow'

  // 再与规则自带等级就高：高风险 → 红；中高风险 → 至少黄
  if (unique.some((id) => HIGH_RULES.includes(id))) level = 'red'
  else if (level === 'blue' && unique.some((id) => MID_HIGH_RULES.includes(id))) level = 'yellow'

  return { ...LEVEL[level], hits: n, hasHistory30d, ruleVersion: RULE_VERSION }
}

// 可重复验证用例：命中 1/2/3/4 条 × 有无 30 天同类历史，加单条高风险规则 RW-011
export const ALERT_GRADE_CASES = [
  { name: '命中 1 条 · 无历史', hits: ['RW-001'], hasHistory30d: false, expect: 'blue' },
  { name: '命中 1 条 · 有 30 天同类历史', hits: ['RW-001'], hasHistory30d: true, expect: 'yellow' },
  { name: '命中 2 条 · 无历史', hits: ['RW-001', 'RW-008'], hasHistory30d: false, expect: 'yellow' },
  { name: '命中 2 条 · 有 30 天同类历史', hits: ['RW-001', 'RW-008'], hasHistory30d: true, expect: 'yellow' },
  { name: '命中 3 条 · 无历史', hits: ['RW-001', 'RW-007', 'RW-008'], hasHistory30d: false, expect: 'yellow' },
  { name: '命中 3 条 · 有 30 天同类历史（旧实现错误落黄）', hits: ['RW-001', 'RW-007', 'RW-008'], hasHistory30d: true, expect: 'red' },
  { name: '命中 4 条 · 无历史', hits: ['RW-001', 'RW-007', 'RW-008', 'RW-012'], hasHistory30d: false, expect: 'red' },
  { name: '命中 4 条 · 有 30 天同类历史', hits: ['RW-001', 'RW-007', 'RW-008', 'RW-012'], hasHistory30d: true, expect: 'red' },
  { name: '单条 RW-011 · 规则自带高风险', hits: ['RW-011'], hasHistory30d: false, expect: 'red' },
]

export const EVENT_TYPES = [
  'risk_alert', 'profile_update', 'work_order_change',
  'knowledge_update', 'large_transaction', 'suspicious_intent',
]
