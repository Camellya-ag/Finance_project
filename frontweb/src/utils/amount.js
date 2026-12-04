// 金额/份额解析：金额统一用整数「分」，份额统一用整数「0.0001 份」。
// 全程不做浮点比较，阈值判断一律「严格大于」（FR-504）。

const CN_DIGIT = { 零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 }
const CN_UNIT = { 十: 10, 百: 100, 千: 1000 }
const NUM_TOKEN = '[\\d,]+(?:\\.\\d+)?|[零〇一二两三四五六七八九十百千万]+'

function cnToInt(str) {
  let total = 0, section = 0, digit = 0
  for (const ch of str) {
    if (ch in CN_DIGIT) digit = CN_DIGIT[ch]
    else if (ch in CN_UNIT) { section += (digit || 1) * CN_UNIT[ch]; digit = 0 }
    else if (ch === '万') { total += (section + digit) * 10000; section = 0; digit = 0 }
    else return null
  }
  return total + section + digit
}

/** 把十进制字符串按 minorPerUnit 转成整数最小单位，不经过浮点运算 */
function toMinor(str, minorPerUnit) {
  const clean = str.replace(/,/g, '')
  if (!/^\d+(?:\.\d+)?$/.test(clean)) return null
  const [intPart, fracPart = ''] = clean.split('.')
  const decimals = minorPerUnit === 100 ? 2 : 4
  const padded = (fracPart + '0'.repeat(decimals)).slice(0, decimals)
  return Number(intPart) * minorPerUnit + Number(padded)
}

/**
 * 提取金额，返回整数分。
 * 支持 10,000.01 元 / 1.5 万 / 一百 / 一百万 / 5 万元；无单位的中文数字按元处理。
 */
export function extractAmount(q) {
  const m = String(q || '').match(new RegExp(`(${NUM_TOKEN})\\s*(万元|万|元)?`))
  if (!m) return null
  const [, token, unit] = m
  const isCn = /[零〇一二两三四五六七八九十百千万]/.test(token)
  if (!unit && !isCn) return null
  const times10000 = unit === '万元' || unit === '万'
  if (isCn) {
    const n = cnToInt(token)
    return n === null ? null : n * (times10000 ? 10000 : 1) * 100
  }
  const minor = toMinor(token, 100)
  return minor === null ? null : minor * (times10000 ? 10000 : 1)
}

/** 提取份额，返回整数 0.0001 份。支持 10,000.0001 份 / 1 万份 / 一万份 */
export function extractShares(q) {
  const m = String(q || '').match(new RegExp(`(${NUM_TOKEN})\\s*(万份|份)`))
  if (!m) return null
  const [, token, unit] = m
  const times10000 = unit === '万份'
  if (/[零〇一二两三四五六七八九十百千万]/.test(token)) {
    const n = cnToInt(token)
    return n === null ? null : n * (times10000 ? 10000 : 1) * 10000
  }
  const minor = toMinor(token, 10000)
  return minor === null ? null : minor * (times10000 ? 10000 : 1)
}

/** 整数最小单位 → 展示文本，不经过浮点 */
export function formatMinor(minor, isShares = false) {
  if (minor === null || minor === undefined || !Number.isFinite(minor)) return '—'
  const unit = isShares ? 10000 : 100
  const int = Math.floor(minor / unit)
  const frac = String(minor % unit).padStart(isShares ? 4 : 2, '0').replace(/0+$/, '')
  const num = int.toLocaleString('zh-CN') + (frac ? `.${frac}` : '')
  return isShares ? `${num} 份` : `¥ ${num}`
}

/** 严格大于阈值（threshold 以元/份为单位） */
export function exceedThreshold(minor, threshold, isShares = false) {
  if (minor === null || minor === undefined || !Number.isFinite(minor)) return false
  return minor > threshold * (isShares ? 10000 : 100)
}
