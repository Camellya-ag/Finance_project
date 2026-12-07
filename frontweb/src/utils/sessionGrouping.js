// 会话按日期分组（OQ-42）：今天、昨天、7 天内、30 天内、更早。
// 后端时间形如 "2026-12-07 10:21:05"（本地时间，无时区），解析失败归入"更早"。
export const SESSION_GROUP_ORDER = ['今天', '昨天', '7 天内', '30 天内', '更早']

function parseSessionTime(value) {
  if (!value) return null
  // "YYYY-MM-DD HH:mm:ss" → 本地时间；ISO 字符串交给 Date 原生解析
  const normalized = typeof value === 'string' && !/T/.test(value) ? value.replace(' ', 'T') : value
  const d = new Date(normalized)
  return Number.isNaN(d.getTime()) ? null : d
}

export function sessionGroupOf(value, now = new Date()) {
  const d = parseSessionTime(value)
  if (!d) return '更早'
  const startOfDay = (dt) => new Date(dt.getFullYear(), dt.getMonth(), dt.getDate()).getTime()
  const diffDays = Math.floor((startOfDay(now) - startOfDay(d)) / 86400000)
  if (diffDays <= 0) return '今天'
  if (diffDays === 1) return '昨天'
  if (diffDays <= 7) return '7 天内'
  if (diffDays <= 30) return '30 天内'
  return '更早'
}

// 输入 [{session_id, title, last_message_time, ...}]，输出 [{label, items}]，组内按时间倒序。
export function groupSessions(sessions, now = new Date()) {
  const groups = new Map(SESSION_GROUP_ORDER.map((label) => [label, []]))
  const sorted = [...(sessions || [])].sort((a, b) => {
    const ta = parseSessionTime(a.last_message_time)?.getTime() ?? 0
    const tb = parseSessionTime(b.last_message_time)?.getTime() ?? 0
    return tb - ta
  })
  for (const s of sorted) {
    groups.get(sessionGroupOf(s.last_message_time, now)).push(s)
  }
  return SESSION_GROUP_ORDER
    .map((label) => ({ label, items: groups.get(label) }))
    .filter((g) => g.items.length > 0)
}
