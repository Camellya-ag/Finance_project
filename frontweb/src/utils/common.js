// 通用工具：审计、事件、流水号、摘要（Mock 原型）

// 演示基准日：保留常量以兼容既有 Mock 数据；所有「今天」判断统一走 today()
export const TODAY = '2026-12-04'

let todayOverride = ''

/** 覆盖「今天」，用于演示风评过期等时间边界场景；传空串恢复取系统日期 */
export function setToday(date) {
  todayOverride = date ? String(date).slice(0, 10) : ''
  return todayOverride || today()
}

/**
 * 统一取当前日期 YYYY-MM-DD（本地时区）。
 * 优先级：setToday 覆盖 > VITE_DEMO_TODAY 配置 > 系统日期。
 */
export function today() {
  if (todayOverride) return todayOverride
  try {
    const configured = import.meta.env?.VITE_DEMO_TODAY
    if (configured) return String(configured).slice(0, 10)
  } catch (e) {
    // 非 Vite 环境（node 验证脚本）下 import.meta 不可用，忽略
  }
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export function traceId() {
  return `tr-${Math.random().toString(16).slice(2, 10)}`
}

export function requestId() {
  return `req-${Date.now().toString(36)}-${Math.random().toString(16).slice(2, 8)}`
}

export function nowText() {
  return new Date().toLocaleString('zh-CN', { hour12: false }).replace(/\//g, '-')
}

let serial = 20261204000
export function nextSerial(prefix = 'TXN') {
  return `${prefix}${++serial}`
}

// 简单字符串摘要，用于二次确认的参数绑定（原型演示，非密码学 hash）
export function digest(input) {
  const str = JSON.stringify(input)
  let h = 5381
  for (let i = 0; i < str.length; i++) h = ((h << 5) + h + str.charCodeAt(i)) | 0
  return Math.abs(h).toString(16).padStart(8, '0')
}

export function isExpired(validUntil, baseDate = today()) {
  return Boolean(validUntil) && validUntil < baseDate
}

export function addOneYear(date = today()) {
  const d = new Date(date)
  d.setFullYear(d.getFullYear() + 1)
  return d.toISOString().slice(0, 10)
}
