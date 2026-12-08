// CustomerSelect 远程搜索竞态测试：旧查询晚返回不得覆盖新候选，loading 只跟随当前查询。
// 受控复现方式：注入可控延时的 fetcher，让两次并发搜索按"新先回、旧后回"的乱序完成。
// 复现阶段（修复前）：src/data/customerSearch.js 不存在，走 legacy 分支断言旧竞态机理；
// 修复后：协调器存在，同一测试验证乱序丢弃、loading 跟随、失败不污染，并接线检查组件确实使用该协调器。
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

let server
let coordinatorFactory = null

before(async () => {
  server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), server: { middlewareMode: true, hmr: false }, appType: 'custom', logLevel: 'silent' })
  try {
    coordinatorFactory = (await server.ssrLoadModule('/src/data/customerSearch.js')).createSearchCoordinator
  } catch {
    coordinatorFactory = null // 修复前该模块不存在，复现阶段走 legacy 分支
  }
})
after(async () => { await server?.close() })

// 可控延时的 deferred 工厂：resolve 时机完全由测试掌控，与真实网络抖动无关
function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

test('复现/回归：乱序响应下候选只跟随最后一次查询', async () => {
  // 【竞态复现】旧实现机理：并发搜索各自独立 await，谁先完成谁后写，
  // 无条件覆盖 candidates——新查询先回、旧查询后回时，候选被旧结果污染。
  // 该复现不依赖实现细节，修复前后都应通过（它刻画的是"为什么需要修"）。
  const legacyResponses = { 王: deferred(), 王建: deferred() }
  const appliedOrder = []
  async function legacySearch(kw) {
    const rows = await legacyResponses[kw].promise
    appliedOrder.push(kw) // 旧行为：最后一次完成的响应无条件成为最终候选
    return rows
  }
  legacySearch('王')
  legacySearch('王建')
  legacyResponses['王建'].resolve([{ id: 2, name: '王建国' }])
  await new Promise((r) => setTimeout(r, 0))
  legacyResponses['王'].resolve([{ id: 9, name: '王大妈' }])
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(appliedOrder, ['王建', '王'],
    '竞态复现成功：旧查询「王」晚于新查询「王建」完成并覆盖候选，最终候选属于旧查询')

  // 【修复验证】协调器必须存在且丢弃乱序的旧响应
  assert.ok(coordinatorFactory, 'src/data/customerSearch.js 必须导出 createSearchCoordinator（修复落地）')
  const responses = { 王: deferred(), 王建: deferred() }
  const committed = []
  const states = []
  const coord = coordinatorFactory({
    fetcher: (kw) => responses[kw].promise,
    onCommit: (kw, rows) => committed.push([kw, rows]),
    onState: (s) => states.push(s),
  })
  coord.search('王')
  coord.search('王建')
  responses['王建'].resolve([{ id: 2, name: '王建国' }])
  await new Promise((r) => setTimeout(r, 0))
  responses['王'].resolve([{ id: 9, name: '王大妈' }])
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(committed, [['王建', [{ id: 2, name: '王建国' }]]],
    '旧查询晚返回被丢弃，候选只提交了新查询的结果')
  assert.equal(coord.loading(), false, '全部完成后 loading 收尾为 false')
})

test('慢的新查询在途时 loading 保持 true，不被旧查询完成提前复位', async () => {
  assert.ok(coordinatorFactory, 'createSearchCoordinator 必须存在')
  const responses = { a: deferred(), ab: deferred() }
  const coord = coordinatorFactory({
    fetcher: (kw) => responses[kw].promise,
    onCommit: () => {},
    onState: () => {},
  })
  coord.search('a')
  coord.search('ab')
  responses['a'].resolve([]) // 旧查询先完成
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(coord.loading(), true, '新查询仍在途，loading 不能被旧查询完成复位')
  responses['ab'].resolve([])
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(coord.loading(), false, '新查询完成后 loading 收尾')
})

test('fetch 失败（返回 null）不污染候选，loading 正常收尾', async () => {
  assert.ok(coordinatorFactory, 'createSearchCoordinator 必须存在')
  const committed = []
  const coord = coordinatorFactory({
    fetcher: async () => null,
    onCommit: (kw, rows) => committed.push([kw, rows]),
    onState: () => {},
  })
  coord.search('x')
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(committed.length, 0, '失败结果不产生提交')
  assert.equal(coord.loading(), false, '失败后 loading 也收尾')
})

test('查询被更新查询取代后，旧查询成功返回也不提交（最新性按发起顺序而非完成顺序）', async () => {
  assert.ok(coordinatorFactory, 'createSearchCoordinator 必须存在')
  const responses = { a: deferred(), ab: deferred(), abc: deferred() }
  const committed = []
  const coord = coordinatorFactory({
    fetcher: (kw) => responses[kw].promise,
    onCommit: (kw, rows) => committed.push(kw),
    onState: () => {},
  })
  coord.search('a')
  coord.search('ab')
  coord.search('abc')
  responses['abc'].resolve([])
  responses['ab'].resolve([])
  responses['a'].resolve([])
  await new Promise((r) => setTimeout(r, 5))
  assert.deepEqual(committed, ['abc'], '三次连发只提交最后一次查询')
})

test('接线检查：CustomerSelect 组件确实使用共享协调器', () => {
  assert.ok(coordinatorFactory, 'createSearchCoordinator 必须存在')
  const source = readFileSync(fileURLToPath(new URL('../src/components/CustomerSelect.vue', import.meta.url)), 'utf-8')
  assert.ok(source.includes('customerSearch'), '组件导入协调器模块')
  assert.ok(source.includes('createSearchCoordinator'), '组件创建协调器实例')
})
