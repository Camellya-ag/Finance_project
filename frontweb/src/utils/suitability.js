// 适当性：统一配置 + 统一检查函数（NFR-01 / OQ-01 / OQ-02 / OQ-04 / FR-208 / FR-209）
import { today } from './common.js'

export const SUITABILITY_RULE_VERSION = 'SUIT-V2024.06'

export const RISK_NAMES = {
  C1: '保守型', C2: '稳健型', C3: '平衡型', C4: '进取型', C5: '激进型',
}

// 需求口径矩阵：C1→R1，C2→R1–R2，依此类推
export const RISK_MATRIX = {
  C1: ['R1'],
  C2: ['R1', 'R2'],
  C3: ['R1', 'R2', 'R3'],
  C4: ['R1', 'R2', 'R3', 'R4'],
  C5: ['R1', 'R2', 'R3', 'R4', 'R5'],
}

export const RISK_ORDER = ['R1', 'R2', 'R3', 'R4', 'R5']

// 问卷分档：0–20 / 21–40 / 41–60 / 61–80 / 81–100
export function scoreToRisk(score) {
  const s = Math.max(0, Math.min(100, Math.round(score)))
  if (s <= 20) return { code: 'C1', name: RISK_NAMES.C1, maxRisk: 'R1' }
  if (s <= 40) return { code: 'C2', name: RISK_NAMES.C2, maxRisk: 'R2' }
  if (s <= 60) return { code: 'C3', name: RISK_NAMES.C3, maxRisk: 'R3' }
  if (s <= 80) return { code: 'C4', name: RISK_NAMES.C4, maxRisk: 'R4' }
  return { code: 'C5', name: RISK_NAMES.C5, maxRisk: 'R5' }
}

export function profileScoreToRisk(score) {
  const s = Math.max(0, Math.min(100, Math.round(score)))
  if (s <= 25) return 'C1'
  if (s <= 40) return 'C2'
  if (s <= 60) return 'C3'
  if (s <= 80) return 'C4'
  return 'C5'
}

// 取更保守者：C1 最保守，C5 最激进
const CONSERVATIVE_ORDER = ['C1', 'C2', 'C3', 'C4', 'C5']
export function conservativeLevel(a, b) {
  if (!a) return b
  if (!b) return a
  return CONSERVATIVE_ORDER.indexOf(a) <= CONSERVATIVE_ORDER.indexOf(b) ? a : b
}

/**
 * 统一适当性检查。推荐与申购都调用本函数。
 * @returns {{is_suitable:boolean, risk_level_match:boolean, need_disclosure:boolean,
 *            rule_version:string, code:number, reason:string, reason_code:string,
 *            formal_code:string, need_manual_review:boolean, internal_diff:boolean,
 *            operation:string}}
 * code: 200 通过；1005 不匹配/过期/熔断；400 参数错误；404 产品不存在。
 * reason_code 与 API接口设计.md 1.3 对齐：LEVEL_EXCEEDED / ASSESSMENT_EXPIRED /
 * ASSESSMENT_MISSING / MANUAL_REVIEW / INCOME_ASSET_LIMIT / PRODUCT_NOT_ON_SALE。
 */
export function checkSuitability(customer, product, { operation = 'purchase', asOf = today() } = {}) {
  const age = Number(customer?.age || 0)
  const base = {
    is_suitable: false,
    risk_level_match: false,
    need_disclosure: false,
    rule_version: SUITABILITY_RULE_VERSION,
    code: 404,
    reason: '',
    reason_code: '',
    formal_code: customer?.formalCode || customer?.riskCode || '',
    // FR-205：问卷等级与研判等级冲突也要人工复核
    need_manual_review: Boolean(customer?.needManualReview),
    internal_diff: false,
    operation,
  }
  if (!customer || !product) return { ...base, reason: '客户或产品不存在，适当性检查暂停，不返回通过' }
  if (!RISK_MATRIX[base.formal_code]) {
    return { ...base, code: 1005, reason_code: 'ASSESSMENT_MISSING', reason: '缺少有效风评等级，需先完成风险测评' }
  }

  const riskIndex = RISK_ORDER.indexOf(product.risk)
  if (riskIndex < 0) return { ...base, reason: `产品风险等级 ${product.risk} 无效，暂停该笔业务` }

  // 赎回不经过适当性检查（FR-209）
  if (operation === 'redeem') {
    return { ...base, code: 200, is_suitable: true, risk_level_match: true, reason: '赎回不经过适当性检查，照常核验' }
  }

  // 风评过期：新申购和推荐拒绝（FR-209）。日期统一走 today()，可由 setToday/VITE_DEMO_TODAY 覆盖
  if (customer.validUntil && customer.validUntil < asOf) {
    return {
      ...base, code: 1005, reason_code: 'ASSESSMENT_EXPIRED',
      reason: `风评有效期至 ${customer.validUntil}，今天 ${asOf} 已过期，需重新测评；新申购与推荐被拒，赎回照常`,
    }
  }

  // FR-205 硬性熔断：API 文档把「年龄 <18 或 >80」归为 1005 / MANUAL_REVIEW，
  // 表现上是 need_manual_review=true + 明确原因，同时本笔不自动通过（需特批）。
  if (age < 18 || age > 80) {
    return {
      ...base, code: 1005, reason_code: 'MANUAL_REVIEW', need_manual_review: true,
      reason: `年龄 ${age} 岁，触发人工审核熔断（FR-205）：未满 18 周岁或超过 80 周岁需特批，本笔不自动通过`,
    }
  }
  const income = Number(customer.annualIncome ?? 0)
  const assets = Number(customer.totalAssets ?? customer.aum ?? 0)
  if (income === 0 && assets < 10000 && riskIndex > 1) {
    return { ...base, code: 1005, reason_code: 'INCOME_ASSET_LIMIT', reason: '无收入且资产不足 1 万元，仅允许 R1–R2' }
  }

  const allowed = RISK_MATRIX[base.formal_code]
  const matched = allowed.includes(product.risk)
  const needDisclosure = matched && product.risk === allowed[allowed.length - 1]
  const internalDiff = (customer.id === 'B' && product.risk === 'R2') || (customer.id === 'A' && product.risk === 'R5')

  return {
    ...base,
    code: matched ? 200 : 1005,
    reason_code: matched ? '' : 'LEVEL_EXCEEDED',
    is_suitable: matched,
    risk_level_match: matched,
    need_disclosure: needDisclosure,
    internal_diff: matched ? false : internalDiff,
    reason: matched
      ? `${base.formal_code} 允许购买 ${allowed.join('–')}，${product.risk} 通过校验`
      : `${base.formal_code} 按需求口径仅允许 ${allowed.join('–')}，${product.risk} 已拦截`,
  }
}

// 可重复验证用例：风评有效/过期边界 + 年龄熔断口径（今天基准由 today() 动态生成）
export function suitabilityCases() {
  const d = new Date(`${today()}T00:00:00`)
  const yesterday = new Date(d)
  yesterday.setDate(yesterday.getDate() - 1)
  const fmt = (x) => `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`
  const base = { id: 'CASE', age: 45, formalCode: 'C3', annualIncome: 100000, totalAssets: 100000 }
  const product = { code: 'R3', risk: 'R3' }
  return [
    {
      name: '风评今天仍有效',
      customer: { ...base, validUntil: fmt(d) }, product,
      expect: { code: 200, is_suitable: true, reason_code: '' },
    },
    {
      name: '风评昨天视为过期',
      customer: { ...base, validUntil: fmt(yesterday) }, product,
      expect: { code: 1005, reason_code: 'ASSESSMENT_EXPIRED' },
    },
    {
      name: '年龄 17 岁需人工审核（FR-205）',
      customer: { ...base, age: 17, validUntil: fmt(d) }, product,
      expect: { code: 1005, reason_code: 'MANUAL_REVIEW', need_manual_review: true },
    },
    {
      name: '年龄 81 岁需人工审核（FR-205）',
      customer: { ...base, age: 81, validUntil: fmt(d) }, product,
      expect: { code: 1005, reason_code: 'MANUAL_REVIEW', need_manual_review: true },
    },
  ]
}
