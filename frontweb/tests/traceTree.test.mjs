// 调用链路建树与横条比例单元测试（OQ-42 ②）：buildTraceRows 按 parent_id 建树，traceBarGeometry 算瀑布条。
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

let buildTraceRows
let traceBarGeometry
let server
before(async () => {
  server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), server: { middlewareMode: true, hmr: false }, appType: 'custom', logLevel: 'silent' })
  const mod = await server.ssrLoadModule('/src/utils/traceTree.js')
  buildTraceRows = mod.buildTraceRows
  traceBarGeometry = mod.traceBarGeometry
})
after(async () => { await server?.close() })

const SPANS = [
  { id: 's1', parent_id: null, name: '加载短期记忆', kind: 'memory', start_ms: 0, duration_ms: 12, status: 'success' },
  { id: 's2', parent_id: null, name: '意图识别', kind: 'intent', start_ms: 12, duration_ms: 410, status: 'success' },
  { id: 's3', parent_id: 's2', name: 'LLM 调用', kind: 'llm', start_ms: 15, duration_ms: 402, status: 'success' },
  { id: 's4', parent_id: null, name: '知识检索', kind: 'retrieval', start_ms: 425, duration_ms: 180, status: 'success' },
]

test('按 parent_id 建树并输出缩进深度', () => {
  const rows = buildTraceRows(SPANS)
  const byId = Object.fromEntries(rows.map((r) => [r.span.id, r.depth]))
  assert.equal(byId.s1, 0, '根节点深度 0')
  assert.equal(byId.s2, 0, '根节点深度 0')
  assert.equal(byId.s3, 1, 's3 是 s2 的子节点，深度 1')
  assert.equal(byId.s4, 0)
})

test('兄弟节点按 start_ms 排序，父节点先于子节点输出', () => {
  const rows = buildTraceRows(SPANS)
  const order = rows.map((r) => r.span.id)
  assert.deepEqual(order, ['s1', 's2', 's3', 's4'])
  assert.ok(order.indexOf('s2') < order.indexOf('s3'), '父节点先于子节点')
})

test('parent_id 找不到对应节点时按根处理', () => {
  const rows = buildTraceRows([{ id: 'x1', parent_id: 'missing', name: '孤儿', kind: 'node', start_ms: 0, duration_ms: 5, status: 'success' }])
  assert.equal(rows.length, 1)
  assert.equal(rows[0].depth, 0)
})

test('自引用与环不死循环', () => {
  const rows = buildTraceRows([
    { id: 'a', parent_id: 'b', name: 'a', kind: 'node', start_ms: 0, duration_ms: 1, status: 'success' },
    { id: 'b', parent_id: 'a', name: 'b', kind: 'node', start_ms: 0, duration_ms: 1, status: 'success' },
    { id: 'c', parent_id: 'c', name: 'c', kind: 'node', start_ms: 0, duration_ms: 1, status: 'success' },
  ])
  assert.equal(rows.length, 3, '所有节点都必须出现在输出里')
})

test('空输入返回空数组', () => {
  assert.deepEqual(buildTraceRows([]), [])
  assert.deepEqual(buildTraceRows(null), [])
})

test('横条比例按 start_ms/duration_ms 相对总耗时计算', () => {
  const { left, width } = traceBarGeometry({ start_ms: 250, duration_ms: 500 }, 1000)
  assert.equal(left, 25)
  assert.equal(width, 50)
})

test('横条最小宽度保证可见，越界钳制在 0–100', () => {
  const tiny = traceBarGeometry({ start_ms: 0, duration_ms: 1 }, 10000)
  assert.ok(tiny.width >= 0.8, '极短的 span 也要有可见宽度')
  const overflow = traceBarGeometry({ start_ms: 900, duration_ms: 500 }, 1000)
  assert.ok(overflow.left + overflow.width <= 100.01, '横条不超出轨道')
  const zero = traceBarGeometry({ start_ms: 0, duration_ms: 0 }, 1000)
  assert.equal(zero.width, 0, '零耗时零宽度')
})

test('总耗时缺失或为零时返回零比例', () => {
  assert.deepEqual(traceBarGeometry({ start_ms: 10, duration_ms: 10 }, 0), { left: 0, width: 0 })
  assert.deepEqual(traceBarGeometry({ start_ms: 10, duration_ms: 10 }, null), { left: 0, width: 0 })
})
