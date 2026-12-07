// 调用链路瀑布图辅助（API 2.14）：按 parent_id 建树、算横条比例。
// span: {id, parent_id, name, kind, start_ms, duration_ms, status, attrs}

// 输出按时间线顺序（先序遍历 + 兄弟按 start_ms 排序）打平的行：
// [{span, depth}]，parent_id 找不到对应节点时按根处理，环引用 visited 集合防死循环。
export function buildTraceRows(spans) {
  if (!Array.isArray(spans) || !spans.length) return []
  const children = new Map()
  const byId = new Map()
  for (const span of spans) {
    if (span?.id == null) continue
    byId.set(span.id, span)
  }
  const roots = []
  for (const span of spans) {
    if (span?.id == null) continue
    const parent = span.parent_id != null ? byId.get(span.parent_id) : null
    if (parent && parent.id !== span.id) {
      if (!children.has(parent.id)) children.set(parent.id, [])
      children.get(parent.id).push(span)
    } else {
      roots.push(span)
    }
  }
  const sortByStart = (list) => list.sort((a, b) => (a.start_ms ?? 0) - (b.start_ms ?? 0))
  sortByStart(roots)
  const rows = []
  const visited = new Set()
  const walk = (span, depth) => {
    if (visited.has(span.id)) return
    visited.add(span.id)
    rows.push({ span, depth })
    const kids = children.get(span.id) || []
    sortByStart(kids)
    for (const kid of kids) walk(kid, depth + 1)
  }
  for (const root of roots) walk(root, 0)
  // 有环导致漏掉的 span 兜底挂在末尾，保证链路完整可见
  for (const span of spans) {
    if (span?.id != null && !visited.has(span.id)) rows.push({ span, depth: 0 })
  }
  return rows
}

// 横条比例：相对整轮 total_ms 的 left/width 百分比，钳制在 [0, 100]，最小宽度 0.8% 保证可见。
export function traceBarGeometry(span, totalMs) {
  const total = Number(totalMs) || 0
  const start = Math.max(0, Number(span?.start_ms) || 0)
  const duration = Math.max(0, Number(span?.duration_ms) || 0)
  if (total <= 0) return { left: 0, width: 0 }
  const left = Math.min(100, (start / total) * 100)
  const width = Math.max(0, Math.min(100 - left, (duration / total) * 100))
  return { left, width: duration > 0 ? Math.max(width, 0.8) : width }
}
