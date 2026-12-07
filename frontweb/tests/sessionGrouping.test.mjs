// 会话按日期分组单元测试（OQ-42）：今天、昨天、7 天内、30 天内、更早；组内按时间倒序。
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

let groupSessions
let sessionGroupOf
let server
before(async () => {
  server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), server: { middlewareMode: true, hmr: false }, appType: 'custom', logLevel: 'silent' })
  const mod = await server.ssrLoadModule('/src/utils/sessionGrouping.js')
  groupSessions = mod.groupSessions
  sessionGroupOf = mod.sessionGroupOf
})
after(async () => { await server?.close() })

// 固定"现在"，避免测试随日期漂移
const NOW = new Date(2026, 11, 7, 15, 0, 0) // 2026-12-07 15:00 本地时间

test('今天 / 昨天 / 7 天内 / 30 天内 / 更早的分组边界', () => {
  assert.equal(sessionGroupOf('2026-12-07 10:21:05', NOW), '今天')
  assert.equal(sessionGroupOf('2026-12-07 00:01:00', NOW), '今天', '今天凌晨也算今天')
  assert.equal(sessionGroupOf('2026-12-06 23:59:00', NOW), '昨天')
  assert.equal(sessionGroupOf('2026-12-05 12:00:00', NOW), '7 天内')
  assert.equal(sessionGroupOf('2026-11-30 12:00:00', NOW), '7 天内', '7 天前整算 7 天内')
  assert.equal(sessionGroupOf('2026-11-29 12:00:00', NOW), '30 天内')
  assert.equal(sessionGroupOf('2026-11-07 12:00:00', NOW), '30 天内', '30 天前整算 30 天内')
  assert.equal(sessionGroupOf('2026-10-01 12:00:00', NOW), '更早')
})

test('无法解析的时间归入更早', () => {
  assert.equal(sessionGroupOf('', NOW), '更早')
  assert.equal(sessionGroupOf(null, NOW), '更早')
  assert.equal(sessionGroupOf('不是时间', NOW), '更早')
})

test('分组输出顺序固定，空组不输出，组内按时间倒序', () => {
  const sessions = [
    { session_id: 'a', title: 'older', last_message_time: '2026-10-01 08:00:00' },
    { session_id: 'b', title: 'today-early', last_message_time: '2026-12-07 08:00:00' },
    { session_id: 'c', title: 'today-late', last_message_time: '2026-12-07 14:00:00' },
    { session_id: 'd', title: 'yesterday', last_message_time: '2026-12-06 20:00:00' },
    { session_id: 'e', title: 'week', last_message_time: '2026-12-03 09:00:00' },
  ]
  const groups = groupSessions(sessions, NOW)
  assert.deepEqual(groups.map((g) => g.label), ['今天', '昨天', '7 天内', '更早'], '组顺序固定且无 30 天内空组')
  const today = groups.find((g) => g.label === '今天')
  assert.deepEqual(today.items.map((s) => s.session_id), ['c', 'b'], '组内按时间倒序')
})

test('空输入返回空数组', () => {
  assert.deepEqual(groupSessions([], NOW), [])
  assert.deepEqual(groupSessions(null, NOW), [])
})
