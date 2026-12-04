// 高保真原型 Mock 数据。口径以 output/02-需求分析 与 决策记录 为准。
import { gradeAlert, RULE_MAP, RULE_VERSION } from '../utils/risk.js'
import { scoreToRisk, conservativeLevel, profileScoreToRisk } from '../utils/suitability.js'
import { TAG_SOURCE_CONFIDENCE, maskName, maskPhone, maskIdCard, maskBankCard } from '../utils/masking.js'
import { TODAY } from '../utils/common.js'

export { scoreToRisk } from '../utils/suitability.js'
export { RULE_MAP, RULE_VERSION } from '../utils/risk.js'

// ---------- 客户 ----------
function withRatios(holdings) {
  const total = holdings.reduce((s, h) => s + h.value, 0)
  return holdings.map((h) => ({ ...h, total, ratio: Number((h.value / total * 100).toFixed(1)) }))
}

function answersFor(rawTarget) {
  const scores = Array(16).fill(1)
  let remain = rawTarget - 16
  for (let i = 0; i < scores.length && remain > 0; i++) {
    const add = Math.min(3, remain)
    scores[i] = 1 + add
    remain -= add
  }
  return Object.fromEntries(scores.map((s, i) => [i + 1, s]))
}

function customer(cfg) {
  const holdings = withRatios(cfg.holdings)
  const questionnaireScore = Math.round((cfg.raw - 16) / 48 * 100)
  const q = scoreToRisk(questionnaireScore)
  const profileScore = Object.values(cfg.profile).reduce((a, b) => a + b, 0)
  const pCode = profileScoreToRisk(profileScore)
  const formalCode = conservativeLevel(q.code, pCode)
  return {
    ...cfg,
    holdings,
    holdingTotal: holdings.reduce((s, h) => s + h.value, 0),
    masked: maskName(cfg.name),
    phone: maskPhone(cfg.phoneRaw),
    idCard: maskIdCard(cfg.idCardRaw),
    bankCard: maskBankCard(cfg.bankCardRaw),
    questionnaireScore,
    questionnaireCode: q.code,
    questionnaireName: q.name,
    profileScores: cfg.profile,
    profileScore,
    profileCode: pCode,
    formalCode,
    formalName: { C1: '保守型', C2: '稳健型', C3: '平衡型', C4: '进取型', C5: '激进型' }[formalCode],
    needManualReview: q.code !== pCode,
    riskCode: formalCode,
    riskName: { C1: '保守型', C2: '稳健型', C3: '平衡型', C4: '进取型', C5: '激进型' }[formalCode],
    answers: answersFor(cfg.raw),
    rawScore: cfg.raw,
    customerLevel: cfg.level,
    professionalStatus: cfg.professionalStatus || '—',
    annualIncome: cfg.annualIncome ?? 360000,
    totalAssets: cfg.aum,
  }
}

export const customers = [
  customer({
    id: 'A', name: '王建国', level: '钻石VIP', professionalStatus: '专业投资者认定中，按普通投资者处理',
    raw: 49, profile: { 基础属性: 18, 投资经验: 16, 风险偏好: 21, 行为异常: 9 },
    age: 45, aum: 30000000, aumLabel: '3,000 万', phoneRaw: '13800136688', idCardRaw: '440301199001021234',
    bankCardRaw: '6222021234567890123', advisor: '林晓', manager: '周敏', status: '正常', validUntil: '2027-06-20',
    tags: [
      { label: '企业主', source: '风评问卷', confidence: 0.9 },
      { label: '15年投资经验', source: '用户自述', confidence: 0.4 },
      { label: '高流动性需求', source: 'AI对话提取', confidence: 0.6 },
      { label: '偏好权益类', source: '风评问卷', confidence: 0.9 },
      { label: '子女教育规划', source: '用户自述', confidence: 0.4 },
    ],
    holdings: [
      { name: '幻方量化中证500指增A号', type: '量化指增', risk: 'R4', industry: '量化策略', value: 2500000, change: '+15.6%' },
      { name: 'XX沪深300增强', type: '指数增强', risk: 'R3', industry: '宽基指数', value: 1000000, change: '+8.5%' },
      { name: 'XX新经济混合', type: '偏股混合', risk: 'R4', industry: '电子科技', value: 800000, change: '+12.3%' },
      { name: 'XX可转债基金', type: '债券型', risk: 'R2', industry: '债券', value: 500000, change: '+5.2%' },
    ],
  }),
  customer({
    id: 'B', name: '陈秀兰', level: '普通客户', raw: 19,
    profile: { 基础属性: 12, 投资经验: 6, 风险偏好: 7, 行为异常: 2 },
    age: 60, aum: 1200000, aumLabel: '120 万', phoneRaw: '13800132233', idCardRaw: '330102196601021622',
    bankCardRaw: '6222021234567891622', advisor: '林晓', manager: '周敏', status: '正常', validUntil: '2027-03-18',
    tags: [
      { label: '退休教师', source: '风评问卷', confidence: 0.9 },
      { label: '本金安全优先', source: '风评问卷', confidence: 0.9 },
      { label: '低风险承受力', source: '风评问卷', confidence: 0.9 },
      { label: '风险偏好保守', source: 'AI对话提取', confidence: 0.6 },
      { label: '关注流动性', source: '用户自述', confidence: 0.4 },
    ],
    holdings: [
      { name: '三年期大额存单', type: 'R1 · 存款', risk: 'R1', industry: '存款', value: 400000, change: '+3.15%' },
      { name: '“安心存”保本理财', type: 'R1 · 银行理财', risk: 'R1', industry: '银行理财', value: 300000, change: '+3.20%' },
      { name: '“稳享”稳健理财', type: 'R2 · 银行理财', risk: 'R2', industry: '银行理财', value: 300000, change: '+3.80%' },
      { name: 'XX稳利纯债基金（风评前历史持仓）', type: 'R2 · 债券', risk: 'R2', industry: '债券', value: 80000, change: '+4.10%' },
      { name: '活期现金', type: 'R1 · 现金', risk: 'R1', industry: '现金', value: 120000, change: '+0.35%' },
    ],
  }),
  customer({
    id: 'C', name: '李伟', level: '金卡', raw: 40,
    profile: { 基础属性: 15, 投资经验: 13, 风险偏好: 17, 行为异常: 7 },
    age: 38, aum: 1800000, aumLabel: '180 万', phoneRaw: '13900138899', idCardRaw: '440301198802034567',
    bankCardRaw: '6222021234567894567', advisor: '顾明', manager: '吴倩', status: '正常', validUntil: '2027-08-12',
    tags: [{ label: '稳健配置', source: '风评问卷', confidence: 0.9 }, { label: '关注子女教育', source: '用户自述', confidence: 0.4 }],
    holdings: [
      { name: 'XX稳健增利债券A', type: '债券型', risk: 'R2', industry: '债券', value: 900000, change: '+4.85%' },
      { name: 'XX平衡优选混合', type: '混合型', risk: 'R3', industry: '多元', value: 600000, change: '+8.60%' },
      { name: 'XX货币市场基金', type: '货币型', risk: 'R1', industry: '金融', value: 300000, change: '+2.10%' },
    ],
  }),
  customer({
    id: 'D', name: '张晓明', level: '白金', raw: 32, needsDisambiguation: true,
    profile: { 基础属性: 18, 投资经验: 15, 风险偏好: 20, 行为异常: 10 },
    age: 42, aum: 1500000, aumLabel: '150 万', phoneRaw: '13700131234', idCardRaw: '440301198401056789',
    bankCardRaw: '6222021234567896789', advisor: '顾明', manager: '吴倩', status: '正常', validUntil: '2027-05-06',
    tags: [{ label: '研判问卷不一致', source: '风评问卷', confidence: 0.9 }],
    holdings: [
      { name: 'XX沪深300增强', type: '指数增强', risk: 'R3', industry: '宽基指数', value: 800000, change: '+8.5%' },
      { name: 'XX稳健增利债券A', type: '债券型', risk: 'R2', industry: '债券', value: 500000, change: '+4.85%' },
      { name: 'XX货币市场基金', type: '货币型', risk: 'R1', industry: '金融', value: 200000, change: '+2.10%' },
    ],
  }),
  customer({
    id: 'E', name: '赵鹏', level: '钻石VIP', raw: 64,
    profile: { 基础属性: 22, 投资经验: 21, 风险偏好: 26, 行为异常: 16 },
    age: 36, aum: 20000000, aumLabel: '2,000 万', phoneRaw: '13600135566', idCardRaw: '440301199002034321',
    bankCardRaw: '6222021234567894321', advisor: '顾明', manager: '吴倩', status: '正常', validUntil: '2027-11-11',
    tags: [{ label: '高波动承受', source: '风评问卷', confidence: 0.9 }],
    holdings: [
      { name: 'XX全球精选QDII', type: 'QDII', risk: 'R4', industry: '海外科技', value: 12000000, change: '+12.40%' },
      { name: 'XX科技创新股票', type: '股票型', risk: 'R4', industry: '电子', value: 6000000, change: '+16.20%' },
      { name: 'XX货币市场基金', type: '货币型', risk: 'R1', industry: '金融', value: 2000000, change: '+2.10%' },
    ],
  }),
  customer({
    id: 'F', name: '客户A', level: '钻石VIP', professionalStatus: '专业投资者认定中，按普通投资者处理', raw: 50,
    profile: { 基础属性: 19, 投资经验: 16, 风险偏好: 22, 行为异常: 8 },
    age: 45, aum: 30000000, aumLabel: '3,000 万', phoneRaw: '13500137788', idCardRaw: '440301199001028888',
    bankCardRaw: '6222021234567898888', advisor: '林晓', manager: '周敏', status: '正常', validUntil: '2027-06-20',
    tags: [{ label: '钻石VIP', source: '风评问卷', confidence: 0.9 }],
    holdings: [{ name: 'XX全球精选QDII', type: 'QDII', risk: 'R4', industry: '海外科技', value: 4800000, change: '+12.40%' }],
  }),
  customer({
    id: 'G', name: '客户B', level: '普通客户', raw: 18,
    profile: { 基础属性: 10, 投资经验: 5, 风险偏好: 6, 行为异常: 2 },
    age: 62, aum: 800000, aumLabel: '80 万', phoneRaw: '13400132299', idCardRaw: '330102196401021234',
    bankCardRaw: '6222021234567891234', advisor: '林晓', manager: '周敏', status: '风评已过期', validUntil: '2025-12-31',
    tags: [{ label: '风评已过期', source: '风评问卷', confidence: 0.9 }],
    holdings: [{ name: 'XX货币市场基金', type: '货币型', risk: 'R1', industry: '金融', value: 800000, change: '+2.10%' }],
  }),
  customer({
    id: 'H', name: '张晓明（同名）', level: '金卡', raw: 32,
    profile: { 基础属性: 17, 投资经验: 15, 风险偏好: 19, 行为异常: 8 },
    age: 41, aum: 600000, aumLabel: '60 万', phoneRaw: '13700138899', idCardRaw: '440301198503047890',
    bankCardRaw: '6222021234567897890', advisor: '林晓', manager: '周敏', status: '正常', validUntil: '2027-09-09',
    tags: [{ label: '需姓名消歧', source: '默认', confidence: 0.2 }],
    holdings: [{ name: 'XX稳健增利债券A', type: '债券型', risk: 'R2', industry: '债券', value: 600000, change: '+4.85%' }],
  }),
]

export const customerById = (id) => customers.find((c) => c.id === id)

// ---------- 客户识别：姓名 /「客户X」别名 / 手机号后 4 位，统一从客户表查找 ----------
/** 按姓名、客户别名或客户编号查找；不做任何硬编码映射 */
export function findCustomerByToken(token) {
  const raw = String(token || '').trim()
  if (!raw) return null
  const lower = raw.toLowerCase()
  const alias = lower.match(/^客户\s*([a-z])$/)
  if (alias) return customers.find((c) => c.id === alias[1].toUpperCase()) || null
  return customers.find((c) => c.name === raw || c.id.toLowerCase() === lower) || null
}

/** 按手机号后 4 位查找，用于同名客户消歧 */
export function findCustomerByPhoneSuffix(suffix) {
  if (!suffix) return null
  return customers.find((c) => (c.phoneRaw || '').endsWith(String(suffix))) || null
}

/**
 * 从自然语言中解析客户。返回 { id, ambiguous, name } 或 null。
 * needsDisambiguation 由客户表提供（客户 D「张晓明」演示同名消歧）。
 */
export function resolveCustomerFromText(text, { phoneSuffix = '', requireDisambiguation = true } = {}) {
  const q = String(text || '')
  const alias = q.match(/客户\s*([a-z])/i)
  if (alias) {
    const hit = findCustomerByToken(`客户${alias[1]}`)
    if (hit) return { id: hit.id, ambiguous: false, name: hit.name }
  }
  for (const c of customers) {
    if (q.includes(c.name)) {
      if (requireDisambiguation && c.needsDisambiguation && !phoneSuffix) {
        return { id: null, ambiguous: true, name: c.name }
      }
      return { id: c.id, ambiguous: false, name: c.name }
    }
  }
  if (phoneSuffix) {
    const hit = findCustomerByPhoneSuffix(phoneSuffix)
    if (hit) return { id: hit.id, ambiguous: false, name: hit.name }
  }
  return null
}

// ---------- 产品 ----------
export const products = [
  { code: 'MMF001', name: 'XX货币市场基金', risk: 'R1', return: '2.10%', min: '1 元', term: '活期', type: '货币型', industry: '金融', manager: '张睿' },
  { code: 'CSH002', name: 'XX现金管理1号', risk: 'R1', return: '2.35%', min: '1 元', term: '7 天+', type: '现金管理', industry: '金融', manager: '张睿' },
  { code: 'GBP003', name: 'XX国债逆回购', risk: 'R1', return: '2.60%', min: '1,000 元', term: '1 天+', type: '国债', industry: '债券', manager: '刘洋' },
  { code: 'BD0021', name: 'XX稳健增利债券A', risk: 'R2', return: '4.85%', min: '1,000 元', term: '6 个月+', type: '债券型', industry: '债券', manager: '刘洋' },
  { code: 'BD0090', name: 'XX季季盈90天', risk: 'R2', return: '3.65%', min: '10,000 元', term: '90 天', type: '债券型', industry: '债券', manager: '何静' },
  { code: 'MX0088', name: 'XX平衡优选混合', risk: 'R3', return: '8.60%', min: '5,000 元', term: '1 年+', type: '混合型', industry: '多元', manager: '赵晴' },
  { code: 'EQ1024', name: 'XX科技创新股票', risk: 'R4', return: '16.20%', min: '10,000 元', term: '2 年+', type: '股票型', industry: '电子', manager: '孙博' },
  { code: 'QD3001', name: 'XX全球精选QDII', risk: 'R4', return: '12.40%', min: '50,000 元', term: '1 年+', type: 'QDII', industry: '海外科技', manager: 'Michael Wu' },
  { code: 'EQ0666', name: 'XX红利价值股票', risk: 'R3', return: '9.30%', min: '5,000 元', term: '1 年+', type: '股票型', industry: '消费', manager: '何静' },
  { code: 'EQ9999', name: 'XX全球科技先锋股票', risk: 'R5', return: '22.00%', min: '100,000 元', term: '3 年+', type: '股票型', industry: '海外科技', manager: 'Michael Wu' },
]

export const productByCode = (code) => products.find((p) => p.code === code)

// ---------- 风控 ----------
function alert(id, customerId, hits, hasHistory30d, opts = {}) {
  const g = gradeAlert(hits, hasHistory30d)
  const rules = hits.map((rid, i) => ({
    id: rid,
    name: RULE_MAP[rid].name,
    hit: opts.evidence?.[i] || RULE_MAP[rid].threshold,
    ruleVersion: RULE_VERSION,
  }))
  return {
    id,
    customerId,
    customer: customerById(customerId)?.name || customerId,
    level: g.key,
    levelLabel: g.label,
    confidence: g.confidence,
    hits: g.hits,
    hasHistory30d,
    ruleVersion: RULE_VERSION,
    title: opts.title || '待核查线索：多规则命中，需人工核查资金来源与交易背景',
    time: opts.time || '2026-12-03 14:32:18',
    amount: opts.amount || '580,000.00',
    status: opts.status || 'pending',
    statusLabel: { pending: '未处理', processing: '处理中', confirmed: '已确认', excluded: '已排除' }[opts.status || 'pending'],
    rules,
    workOrder: opts.workOrder || null,
    source: opts.source || 'rule_engine',
    reportStatus: opts.reportStatus || '未上报',
    trace: opts.trace || `tr-${id.slice(-6)}`,
    handleResult: opts.handleResult || '',
  }
}

export const initialAlerts = [
  alert('ALT20261203008', 'B', ['RW-001', 'RW-002', 'RW-007', 'RW-009'], false, {
    amount: '580,000.00', workOrder: 'WO20261203015',
    evidence: [
      'RW-001：单日累计现金交易 58 万元 ≥ 5 万元阈值',
      'RW-002：7 日内 23 笔且累计 58 万元 ≥ 20 笔 / 10 万元阈值，单笔均低于报告线',
      'RW-007：30 日内开户 3 次 ≥ 3 次阈值',
      'RW-009：30 日内 5 笔 49,999 元「整数减 1」交易 ≥ 5 笔阈值',
    ],
    title: '待核查线索：4 条规则命中，请核查资金来源',
  }),
  // 修复：原 RW-006 需要「单日交易 ≥ 年收入 36 万 ×3 = 108 万」，23.6 万元并不成立。
  // 条件不成立不能算命中，故去掉 RW-006，仅保留 RW-001，分级由 gradeAlert 重新计算。
  alert('ALT20261203007', 'A', ['RW-001'], false, {
    amount: '236,000.00', status: 'processing', workOrder: 'WO20261203014',
    evidence: ['RW-001：单日累计现金交易 23.6 万元 ≥ 5 万元阈值'],
    title: '待核查线索：单日大额现金交易，处理中待核查资金来源',
  }),
  // 修复：状态「已确认」与处置结论必须一致，不再写「予以排除」
  alert('ALT20261203006', 'C', ['RW-001'], false, {
    amount: '86,000.00', status: 'confirmed', workOrder: 'WO20261203013', handleResult: '核实为客户购房款，有合理商业目的，已确认该笔交易为正常并留痕',
    evidence: ['RW-001：单笔现金交易 8.6 万元 ≥ 5 万元阈值'],
    title: '待核查线索：单笔大额现金交易留痕',
  }),
  alert('ALT20261202004', 'E', ['RW-003'], true, {
    amount: '120,000.00', status: 'excluded', workOrder: 'WO20261202009', handleResult: '核实为客户临时资金周转，30 天内已排除',
    evidence: ['RW-003：入账后 6 小时内转出 11.4 万元，占入账 12 万元的 95% ≥ 90%，且转出 ≥ 5 万元'],
    title: '待核查线索：资金快进快出，30 天内存在同类历史',
  }),
  alert('ALT20261202003', 'D', ['RW-011'], false, {
    amount: '128,000.00', workOrder: 'WO20261202008',
    evidence: ['RW-011：交易对手方位于 FATF 灰名单地区，金额 12.8 万元 ≥ 1 万元阈值'],
    title: '待核查线索：涉及高风险国家/地区资金往来',
  }),
]

export const suspiciousRecords = [
  { id: 'SUS20261204001', customerId: 'A', customer: '王建国', sessionId: 's-demo-cs-01', count: 3, keyword: '拆分转账 / 规避大额报告', time: '2026-12-04 14:36:10', alertId: null, note: '同一会话第 3 次询问转账限额，已发布 suspicious_intent' },
]

export const eventFeed = [
  { time: '14:36:10', event: 'suspicious_intent', from: '客服 Agent', to: '风控 Agent', detail: '客户王建国同一会话第 3 次询问规避大额报告，生成关注记录', color: 'purple' },
  { time: '14:32:20', event: 'risk_alert', from: '风控 Agent', to: '投顾 / 客服 Agent', detail: 'ALT20261203008 已广播，客户风险标记更新', color: 'red' },
  { time: '14:31:56', event: 'large_transaction', from: '业务操作 Agent', to: '风控 Agent', detail: '申购 58 万元，触发大额交易规则', color: 'orange' },
  { time: '11:06:44', event: 'profile_update', from: '业务操作 Agent', to: '投顾 Agent', detail: '客户王建国风评重做完成，画像缓存已失效', color: 'blue' },
  { time: '09:48:07', event: 'work_order_change', from: '风控 Agent', to: '工单系统', detail: 'WO20261203013 进入待审核', color: 'green' },
  { time: '08:20:02', event: 'knowledge_update', from: '管理员', to: '客服 Agent', detail: '个人理财产品手册 v2.8 发布，旧版切片不再召回', color: 'blue' },
]

// ---------- 工单 ----------
export const workOrders = [
  { id: 'WO20261203015', title: '客户陈秀兰待核查线索跟进', type: '风险核查', subType: '可疑交易上报', customer: '陈秀兰', customerId: 'B', priority: '紧急', status: '待处理', handler: '待分派', submitter: '徐涛', created: '2026-12-03 14:32:20', source: 'ALT20261203008', desc: '4 条反洗钱规则命中，红色待核查线索，按流程完成初审并留痕。', flow_log: [{ time: '2026-12-03 14:32:20', from: '', to: '待处理', action: 'create', user: 'system', note: '由预警自动创建' }] },
  { id: 'WO20261203014', title: '客户王建国待核查线索跟进', type: '风险核查', subType: '可疑交易上报', customer: '王建国', customerId: 'A', priority: '普通', status: '处理中', handler: '徐涛', submitter: '徐涛', created: '2026-12-03 11:06:44', source: 'ALT20261203007', desc: '已调取近 30 天同类交易记录，待形成处置结论。', flow_log: [{ time: '2026-12-03 11:06:46', from: '待处理', to: '处理中', action: 'assign', user: 'admin', note: '' }] },
  { id: 'WO20261203013', title: '客户李伟大额交易留痕', type: '风险核查', subType: '可疑交易上报', customer: '李伟', customerId: 'C', priority: '普通', status: '待审核', handler: '徐涛', submitter: '徐涛', created: '2026-12-03 09:48:07', source: 'ALT20261203006', desc: '单笔 8.6 万元申购，蓝色待核查线索，已完成初审。', flow_log: [{ time: '2026-12-03 10:02:11', from: '处理中', to: '待审核', action: 'submit', user: '徐涛', note: '' }] },
  { id: 'WO20261202009', title: '客户赵鹏快进快出线索核查', type: '风险核查', subType: '可疑交易上报', customer: '赵鹏', customerId: 'E', priority: '普通', status: '已完成', handler: '徐涛', submitter: '徐涛', created: '2026-12-02 21:15:35', source: 'ALT20261202004', desc: '核实为客户临时资金周转，已排除。', flow_log: [{ time: '2026-12-02 22:10:00', from: '待审核', to: '已完成', action: 'approve', user: 'admin', note: '结论：已排除' }] },
  { id: 'WO20261202008', title: '客户张晓明高风险地区交易线索', type: '风险核查', subType: '可疑交易上报', customer: '张晓明', customerId: 'D', priority: '紧急', status: '已驳回', handler: '徐涛', submitter: '徐涛', created: '2026-12-02 23:41:22', source: 'ALT20261202003', desc: '初步证据不足，驳回补证后可重新提交。', flow_log: [{ time: '2026-12-03 08:30:00', from: '待审核', to: '已驳回', action: 'reject', user: 'admin', note: '证据不足' }] },
  { id: 'WO20261201006', title: '客户王建国 10 万元申购受理', type: '业务办理', subType: '申购', customer: '王建国', customerId: 'A', priority: '普通', status: '已完成', handler: 'system', submitter: '林晓', created: '2026-12-01 10:22:18', source: 'TX20261201006', desc: '适当性校验通过，二次确认完成后生成流水。', systemClosed: true, flow_log: [] },
  { id: 'WO20261128003', title: '客户陈秀兰联系方式变更', type: '信息变更', subType: '信息变更', customer: '陈秀兰', customerId: 'B', priority: '普通', status: '已完成', handler: 'system', submitter: '周敏', created: '2026-11-28 15:20:40', source: 'REQ20261128003', desc: '已核实客户身份并更新手机号。', systemClosed: true, flow_log: [] },
  { id: 'WO20261127002', title: '客户投诉：赎回进度查询反馈', type: '投诉建议', subType: '投诉建议', customer: '王建国', customerId: 'A', priority: '特急', status: '处理中', handler: '周敏', submitter: '周敏', created: '2026-11-27 09:12:05', source: 'COMP20261127002', desc: '首问责任人持续跟进，优先级为特急。', flow_log: [{ time: '2026-11-27 10:00:00', from: '待处理', to: '处理中', action: 'assign', user: 'admin', note: '' }] },
]

// 合法迁移只有 API 设计 §2.9 的 7 条，导入自 utils/workorder
export { WORK_ORDER_TRANSITIONS, WORK_ORDER_STATUS, MANUAL_ORDER_TYPES } from '../utils/workorder.js'

// ---------- 知识库 ----------
export const knowledgeDocs = [
  { id: 'KD001', name: '高频问答对.txt', collection: 'FAQ 知识库', version: 'v3', chunks: 39, audience: '公开', status: '已发布', updated: '2026-11-20', owner: '客服中心', size: '86 KB' },
  { id: 'KD002', name: '个人理财产品手册.md', collection: '产品知识库', version: 'v2.8', chunks: 42, audience: '公开', status: '已发布', updated: '2026-11-18', owner: '产品中心', size: '124 KB' },
  { id: 'KD003', name: '企业金融服务方案.md', collection: '产品知识库', version: 'v2.3', chunks: 28, audience: '公开', status: '已发布', updated: '2026-10-30', owner: '机构金融', size: '98 KB' },
  { id: 'KD004', name: '高净值客户服务规范.md', collection: '产品知识库', version: 'v2.1', chunks: 31, audience: '内部', status: '已发布', updated: '2026-10-22', owner: '私人银行部', size: '76 KB' },
  { id: 'KD005', name: '个人投资者适当性管理指南.md', collection: '政策知识库', version: 'v3.2', chunks: 36, audience: '公开', status: '已发布', updated: '2026-09-15', owner: '合规管理', size: '112 KB' },
  { id: 'KD006', name: '反洗钱合规操作手册.md', collection: '政策知识库', version: 'v4.1', chunks: 54, audience: '内部', status: '已发布', updated: '2026-09-12', owner: '风控合规', size: '148 KB' },
  { id: 'KD007', name: '理财产品销售管理办法.md', collection: '政策知识库', version: 'v3.0', chunks: 33, audience: '内部', status: '已发布', updated: '2026-09-10', owner: '产品管理', size: '105 KB' },
  { id: 'KD008', name: '公司新人指南.md', collection: 'FAQ 知识库', version: 'v3.2', chunks: 25, audience: '内部', status: '已发布', updated: '2026-08-28', owner: '运营管理', size: '64 KB' },
  { id: 'KD009', name: '演示新增-产品问答补充.txt', collection: 'FAQ 知识库', version: 'v1', chunks: 12, audience: '公开', status: '待发布', updated: '2026-12-04', owner: '系统管理员', size: '28 KB', demoAdded: true },
]

export function collectionsFromDocs(docs = knowledgeDocs) {
  return [
    { name: 'FAQ 知识库', code: 'fin_faq_collection', index: 'HNSW', threshold: 0.75, status: '健康' },
    { name: '产品知识库', code: 'fin_product_collection', index: 'IVF_FLAT', threshold: 0.7, status: '健康' },
    { name: '政策知识库', code: 'fin_policy_collection', index: 'IVF_FLAT', threshold: 0.7, status: '健康' },
  ].map((c) => ({ ...c, count: docs.filter((d) => d.collection === c.name && d.status !== '过期').reduce((s, d) => s + d.chunks, 0) }))
}

export const knowledgeCollections = collectionsFromDocs()

export const knowledgeSearchResults = [
  { name: 'FAQ · 基金申购后多久确认份额？', source: '高频问答对.txt', score: 0.91, version: 'v3', audience: '公开', status: '已发布', snippet: 'T 日 15:00 前提交的申购申请，T+1 个工作日确认份额，T+2 可查询。' },
  { name: '产品手册 · 赎回资金到账时间', source: '个人理财产品手册.md', score: 0.86, version: 'v2.8', audience: '公开', status: '已发布', snippet: '货币基金 T+1 到账，债券及混合型基金通常为 T+2 至 T+4 个工作日。' },
  { name: '政策 · 投资者适当性匹配要求', source: '个人投资者适当性管理指南.md', score: 0.79, version: 'v3.2', audience: '公开', status: '已发布', snippet: 'C1 客户仅可购买 R1 风险等级产品，C2 客户可购买 R1–R2 产品。' },
  { name: '内部 · 高净值客户转介规范', source: '高净值客户服务规范.md', score: 0.88, version: 'v2.1', audience: '内部', status: '已发布', snippet: '私行转介须记录客户意向并创建转介工单，本期不做客户分层核档。' },
]

// ---------- 问卷 ----------
// 16 题均衡量风险承受能力；行为异常只出现在画像四维研判中（OQ-02 / OQ-25）
export const questionnaire = [
  { id: 1, dim: '基础属性', q: '您的年龄区间是？', options: [['18–30 岁', 3], ['31–50 岁', 4], ['51–65 岁', 2], ['65 岁以上', 1]] },
  { id: 2, dim: '基础属性', q: '您的主要收入来源是？', options: [['工资等稳定收入', 3], ['经营所得，波动较大', 4], ['退休金 / 固定收益', 2], ['暂无稳定收入', 1]] },
  { id: 3, dim: '基础属性', q: '您可用于投资的金融资产约为？', options: [['10 万元以下', 1], ['10–100 万元', 2], ['100–600 万元', 3], ['600 万元以上', 4]] },
  { id: 4, dim: '基础属性', q: '您需要负担的家庭支出压力？', options: [['较重（子女教育/赡养）', 1], ['一般', 2], ['较轻', 3], ['无负担', 4]] },
  { id: 5, dim: '投资经验', q: '您的投资经验年限是？', options: [['不足 1 年', 1], ['1–5 年', 2], ['5–15 年', 3], ['15 年以上', 4]] },
  { id: 6, dim: '投资经验', q: '您投资过下列哪类产品？', options: [['仅存款 / 货币基金', 1], ['债券 / 银行理财', 2], ['混合基金 / 股票', 3], ['衍生品 / 私募 / 跨境', 4]] },
  { id: 7, dim: '投资经验', q: '您的交易频率通常是？', options: [['几乎不交易', 1], ['每季度数次', 2], ['每月数次', 3], ['每周多次', 4]] },
  { id: 8, dim: '投资经验', q: '您对金融产品风险收益特征的理解程度？', options: [['不了解', 1], ['略有了解', 2], ['比较了解', 3], ['非常了解', 4]] },
  { id: 9, dim: '风险偏好', q: '您能接受的最大本金亏损比例是？', options: [['不能接受任何亏损', 1], ['5% 以内', 2], ['10%–20%', 3], ['20% 以上', 4]] },
  { id: 10, dim: '风险偏好', q: '您的主要投资目标是？', options: [['本金安全，跑赢存款', 1], ['稳健增值', 2], ['较高收益，可承受波动', 3], ['追求高收益，愿意承担大风险', 4]] },
  { id: 11, dim: '风险偏好', q: '若持仓一个月内下跌 10%，您会？', options: [['立即全部卖出', 1], ['卖出一部分', 2], ['继续持有观察', 3], ['逢低加仓', 4]] },
  { id: 12, dim: '风险偏好', q: '您偏好的投资期限是？', options: [['3 个月以内', 1], ['3–12 个月', 2], ['1–3 年', 3], ['3 年以上', 4]] },
  { id: 13, dim: '波动承受', q: '单一产品占总投资资产的比例，您通常接受？', options: [['低于 20%', 1], ['20%–40%', 2], ['40%–60%', 3], ['高于 60%', 4]] },
  { id: 14, dim: '波动承受', q: '您是否愿意使用杠杆或借贷资金投资？', options: [['不愿意', 1], ['仅小额尝试', 2], ['可以考虑', 3], ['愿意', 4]] },
  { id: 15, dim: '波动承受', q: '面对短期消息导致的价格波动，您会？', options: [['立即调整全部计划', 1], ['小幅调整', 2], ['按原计划持有', 3], ['视为机会加仓', 4]] },
  { id: 16, dim: '波动承受', q: '为追求更高收益，您愿意承受的最大年度回撤是？', options: [['不能接受回撤', 1], ['5% 以内', 2], ['10%–20%', 3], ['20% 以上', 4]] },
]

export const PROFILE_DIMENSIONS = [
  { key: '基础属性', max: 25 }, { key: '投资经验', max: 25 }, { key: '风险偏好', max: 30 }, { key: '行为异常', max: 20 },
]

export function calculateQuestionnaire(answers) {
  const raw = questionnaire.reduce((s, q) => s + (Number(answers[q.id]) || 0), 0)
  const score = Math.round((raw - 16) / 48 * 100)
  return { raw, score: Math.max(0, Math.min(100, score)), ...scoreToRisk(score) }
}

// ---------- 图谱 ----------
export const graphNodeTypes = [
  { key: 'customer', label: '客户', color: '#c9a84c' },
  { key: 'product', label: '产品', color: '#2f6bff' },
  { key: 'industry', label: '行业', color: '#7c3aed' },
  { key: 'market', label: '市场', color: '#16a34a' },
  { key: 'risk', label: '风险等级', color: '#dc2626' },
  { key: 'manager', label: '基金经理', color: '#e08a0b' },
]

const NODE_POS = [[0, 0], [-165, -115], [170, -108], [-195, 62], [180, 72], [-55, -180], [90, 178], [-250, -28], [252, -18], [-60, 190], [255, 158], [-255, 172]]

export function graphForCustomer(customerId) {
  const c = customerById(customerId) || customers[0]
  const nodes = [{ id: 'c', label: c.name, type: 'customer', x: 0, y: 0, r: 30 }]
  const edges = []
  const industries = new Set()
  c.holdings.slice(0, 4).forEach((h, i) => {
    const p = `p${i}`
    nodes.push({ id: p, label: h.name.replace('XX', '').slice(0, 8), type: 'product', x: NODE_POS[i + 1][0], y: NODE_POS[i + 1][1], r: 19 })
    edges.push(['c', p, '持有'])
    nodes.push({ id: `r${i}`, label: h.risk, type: 'risk', x: -180 + i * 115, y: -190, r: 16 })
    edges.push([p, `r${i}`, '风险等级'])
    if (!industries.has(h.industry)) {
      industries.add(h.industry)
      const idx = industries.size
      nodes.push({ id: `i${idx}`, label: h.industry, type: 'industry', x: -250 + (idx - 1) * 45, y: -30, r: 17 })
      edges.push([p, `i${idx}`, '属于行业'])
    }
    nodes.push({ id: `m${i}`, label: 'A股市场', type: 'market', x: -150 + i * 110, y: 195, r: 17 })
    edges.push([p, `m${i}`, '投资市场'])
  })
  const product = products.find((p) => p.name === c.holdings[0]?.name)
  if (product) {
    nodes.push({ id: 'f', label: `基金经理·${product.manager}`, type: 'manager', x: 255, y: 158, r: 17 })
    edges.push(['p0', 'f', '管理'])
  }
  return { nodes, edges, customer: c.name }
}

export const graphNodes = graphForCustomer('A').nodes
export const graphEdges = graphForCustomer('A').edges
export const graphCatalog = Array.from({ length: 128 }, (_, i) => ({ id: `g${i}`, label: `实体 ${i + 1}` }))
export const graphStats = {
  nodes: graphCatalog.length,
  relations: 246,
  nodeTypes: 6,
  relationTypes: 6,
  lastSync: '2026-12-03 02:00',
}

// 5 个关系类问题的 GraphRAG vs 纯 RAG 命中实体数（GraphRAG 每题不少于纯 RAG，≥3 题更多）
export const graphCompareCases = [
  { q: '客户王建国持有的产品属于哪些行业？', rag: 3, graph: 5 },
  { q: '客户王建国和客户A有没有共同持仓？', rag: 1, graph: 3 },
  { q: '幻方量化中证500的基金经理还管理哪些产品？', rag: 2, graph: 4 },
  { q: '哪些产品属于电子科技行业？', rag: 3, graph: 3 },
  { q: '客户陈秀兰的持仓分布在哪些风险等级？', rag: 2, graph: 4 },
]

// ---------- NL2SQL ----------
function fmtMoney(v) { return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2 }) }

export const sqlResults = {
  holdings: {
    sql: 'SELECT p.product_name, p.risk_level, h.current_value\nFROM fin_holdings h JOIN fin_product p ON h.product_id = p.id\nWHERE h.customer_id = 10001\nORDER BY h.current_value DESC LIMIT 100;',
    columns: ['产品名称', '风险等级', '市值（元）', '占比'],
    rows: customerById('A').holdings.map((h) => [h.name, h.risk, fmtMoney(h.value), `${h.ratio}%`]),
    interpretation: `客户王建国当前持仓 4 只，持仓合计约 480 万元（其 AUM 为 3,000 万元，差额为存款等非持仓资产）。量化策略占比 ${customerById('A').holdings[0].ratio}%，为第一大持仓；权益类合计占比约 ${(customerById('A').holdings[0].ratio + customerById('A').holdings[2].ratio).toFixed(1)}%。`,
    time: '1.24 s', rowCount: 4, limited: false,
  },
  stats: {
    sql: 'SELECT customer_level, COUNT(*) AS customer_count, ROUND(SUM(total_assets)/10000, 2) AS aum_wan\nFROM fin_customer_profile GROUP BY customer_level ORDER BY aum_wan DESC LIMIT 100;',
    columns: ['客户等级', '客户数', 'AUM（万元）'],
    rows: Object.entries(customers.reduce((acc, c) => { acc[c.level] = acc[c.level] || { n: 0, aum: 0 }; acc[c.level].n++; acc[c.level].aum += c.aum; return acc }, {}))
      .map(([k, v]) => [k, String(v.n), (v.aum / 10000).toFixed(2)]).sort((a, b) => Number(b[2]) - Number(a[2])),
    interpretation: `演示样本共 ${customers.length} 位客户，AUM 合计 ${(customers.reduce((s, c) => s + c.aum, 0) / 10000).toFixed(0)} 万元；客户 A 的 AUM 3,000 万元，持仓市值 480 万元，两者不可混用。`,
    time: '0.87 s', rowCount: 8, limited: false,
  },
}

export function buildSqlResult(intent, { customerId = 'A' } = {}) {
  const c = customerById(customerId) || customers[0]
  const map = {
    holdings: sqlResults.holdings,
    customer_stats: sqlResults.stats,
    returns: {
      sql: 'SELECT product_name, annual_return, risk_level FROM fin_product ORDER BY annual_return DESC LIMIT 20;',
      columns: ['产品', '预期年化', '风险等级'],
      rows: products.slice(0, 5).map((p) => [p.name, p.return, p.risk]),
      interpretation: '展示前 5 只产品的预期年化收益，仅用于演示，不构成收益承诺。', time: '0.72 s', rowCount: 5, limited: false,
    },
    transactions: {
      sql: 'SELECT txn_no, product_name, amount, txn_type, txn_time\nFROM fin_transaction WHERE customer_id = 10001\nORDER BY txn_time DESC LIMIT 100;',
      columns: ['流水号', '产品', '金额（元）', '类型', '时间'],
      rows: [['TXN20261201006', 'XX稳健增利债券A', '100,000.00', '申购', '2026-12-01 10:22:18'], ['TXN20261115003', 'XX货币市场基金', '50,000.00', '申购', '2026-11-15 09:41:02'], ['TXN20261022011', 'XX沪深300增强', '30,000.00', '赎回', '2026-10-22 15:08:44']],
      interpretation: '近 30 天共 3 笔交易，含 2 笔申购与 1 笔赎回；金额与产品来自 Mock 流水。', time: '0.96 s', rowCount: 3, limited: false,
    },
    product_stats: {
      sql: 'SELECT risk_level, COUNT(*) AS product_count FROM fin_product GROUP BY risk_level ORDER BY risk_level LIMIT 100;',
      columns: ['风险等级', '产品数'],
      rows: ['R1', 'R2', 'R3', 'R4', 'R5'].map((r) => [r, String(products.filter((p) => p.risk === r).length)]),
      interpretation: '在售产品覆盖 R1–R5，其中 R5 仅用于演示客户 A 的适当性拦截场景。', time: '0.65 s', rowCount: 5, limited: false,
    },
    workorders: {
      sql: 'SELECT order_no, title, status, priority FROM biz_work_order ORDER BY created_at DESC LIMIT 100;',
      columns: ['工单号', '标题', '状态', '优先级'],
      rows: workOrders.slice(0, 6).map((o) => [o.id, o.title, o.status, o.priority]),
      interpretation: '展示最近 6 张工单；列表范围按角色过滤，管理员可见全部。', time: '0.58 s', rowCount: 6, limited: false,
    },
  }
  const r = map[intent] || map.holdings
  return { ...r, dataTime: '2026-12-04 16:00', intent, customer: c.name }
}

// ---------- 演示脚本 ----------
export const demoScenarios = [
  { id: 1, title: '客户 A 完整旅程', desc: '开户 → 风评 → 咨询 → 申购 → 持仓 → 风控触发 → 工单处理', target: 'profile', color: 'blue', steps: [
    { label: '查看客户A画像', route: '/profile' }, { label: '风评问卷', route: '/assessment' },
    { label: '客服咨询', route: '/customer-service' }, { label: '业务申购', route: '/operator' },
    { label: '风控预警', route: '/risk' }, { label: '工单处置', route: '/workorders' },
  ] },
  { id: 2, title: '客户 B 风控触发', desc: '4 条规则命中 → 红色待核查线索 → 工单处置', target: 'risk', color: 'red', steps: [
    { label: '查看红色预警', route: '/risk' }, { label: '工单处置', route: '/workorders' },
  ] },
  { id: 3, title: '多 Agent 联动', desc: '客服 suspicious_intent → 风控关注记录 → 工单变更', target: 'customer-service', color: 'orange', steps: [
    { label: '客服触发关注', route: '/customer-service' }, { label: '风控查看', route: '/risk' },
    { label: '事件总线', route: '/dashboard' },
  ] },
  { id: 4, title: 'NL2SQL 安全查询', desc: '自然语言 → SQL → 结果解读，含 12 个安全用例', target: 'analyst', color: 'purple', steps: [
    { label: '打开数据分析', route: '/analyst' },
  ] },
  { id: 5, title: 'GraphRAG 对比', desc: '5 个关系类问题 · 纯 RAG 与图谱融合命中对比', target: 'graph', color: 'green', steps: [
    { label: '图谱对比', route: '/graph' }, { label: '投顾推荐', route: '/advisor' },
  ] },
]

// ---------- 意图测试集（FR-501，8 类意图各 1 句 + 2 句同义改写中的 10 句） ----------
export const intentTestSet = [
  { text: '帮客户A申购10万XX稳健增利债券A', intent: 'purchase' },
  { text: '给客户A买入10万元债券基金', intent: 'purchase' },
  { text: '为客户A赎回1万份货币基金', intent: 'redeem' },
  { text: '把客户A的50万转到客户B', intent: 'transfer' },
  { text: '帮客户B向客户B转账五万元', intent: 'transfer' },
  { text: '给客户A重新做风险测评', intent: 'risk_reassess' },
  { text: '把客户B的手机号改成13900132233', intent: 'info_update' },
  { text: '查询XX货币市场基金的起投金额', intent: 'product_query' },
  { text: '对客户A的异常交易做可疑上报', intent: 'suspicious_report' },
  { text: '为客户A创建投诉建议工单', intent: 'workorder_create' },
]

// FR-504 阈值边界用例。金额 minor 单位=分，份额 minor 单位=0.0001 份；判断为严格大于。
export const amountBoundaryCases = [
  { text: '帮客户A申购10,000元XX稳健增利债券A', intent: 'purchase', expectMinor: 1000000, expectDisplay: '10,000 元', expectConfirm: false },
  { text: '帮客户A申购10,000.01元XX稳健增利债券A', intent: 'purchase', expectMinor: 1000001, expectDisplay: '10,000.01 元', expectConfirm: true },
  { text: '把客户A的50,000元转到客户B', intent: 'transfer', expectMinor: 5000000, expectDisplay: '50,000 元', expectConfirm: false },
  { text: '把客户A的50,000.01元转到客户B', intent: 'transfer', expectMinor: 5000001, expectDisplay: '50,000.01 元', expectConfirm: true },
  { text: '为客户A赎回10,000份XX稳健增利债券A', intent: 'redeem', expectMinor: 100000000, expectDisplay: '10,000 份', expectConfirm: false },
  { text: '为客户A赎回10,000.0001份XX稳健增利债券A', intent: 'redeem', expectMinor: 100000001, expectDisplay: '10,000.0001 份', expectConfirm: true },
]

export const RAG_THRESHOLDS = { faq: 0.75, product: 0.7, policy: 0.7 }
export const CONFIRM_THRESHOLDS = { purchase: 10000, transfer: 50000, redeem: 10000 }
export const CONFIRM_TTL_MS = 5 * 60 * 1000
export const FUSION_WEIGHTS = { vector: 0.6, graph: 0.4 }
export const TODAY_DATE = TODAY
