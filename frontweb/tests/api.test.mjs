import { after, before, beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

let server
let apiModule
const nativeFetch = globalThis.fetch
const previousMode = process.env.VITE_USE_MOCK
const storage = new Map()
const events = []
before(async () => {
  process.env.VITE_USE_MOCK = 'false'
  globalThis.sessionStorage = {
    getItem: (key) => storage.get(key) || null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  }
  globalThis.window = { location: { origin: 'http://localhost' }, dispatchEvent: (event) => events.push(event.type) }
  globalThis.CustomEvent = class extends Event {}
  server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), server: { middlewareMode: true, hmr: false }, appType: 'custom' })
  apiModule = await server.ssrLoadModule('/src/api/index.js')
})
after(async () => {
  globalThis.fetch = nativeFetch
  delete globalThis.sessionStorage
  delete globalThis.window
  if (previousMode === undefined) delete process.env.VITE_USE_MOCK
  else process.env.VITE_USE_MOCK = previousMode
  await server?.close()
})
beforeEach(() => { storage.clear(); events.length = 0 })
function json(code, data = null, status = 200, headers = {}) {
  return new Response(JSON.stringify({ code, message: 'test', data }), { status, headers: { 'Content-Type': 'application/json', ...headers } })
}
function stream(text, size = 1) {
  const bytes = new TextEncoder().encode(text)
  return new Response(new ReadableStream({ start(controller) {
    for (let i = 0; i < bytes.length; i += size) controller.enqueue(bytes.slice(i, i + size))
    controller.close()
  } }), { headers: { 'Content-Type': 'text/event-stream', 'X-Renewed-Token': 'renewed-test-token' } })
}
test('HTTP 200 preserves business code and money strings, renews token', async () => {
  apiModule.setToken('initial-test-token')
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.headers.Authorization, 'Bearer initial-test-token')
    return json(1005, { min_amount: '10000.01', is_suitable: false }, 200, { 'X-Renewed-Token': 'renewed-test-token' })
  }
  const result = await apiModule.api.suitabilityCheck({ customer_id: 1, product_id: 2 })
  assert.equal(result.code, 1005)
  assert.equal(result.data.min_amount, '10000.01')
  assert.equal(apiModule.getToken(), 'renewed-test-token')
})
test('403 preserves session and emits permission notice', async () => {
  apiModule.setToken('initial-test-token')
  apiModule.saveSession({ user: { id: 1 } })
  globalThis.fetch = async () => json(403, null, 403)
  assert.equal((await apiModule.api.knowledgeList()).code, 403)
  assert.equal(apiModule.getToken(), 'initial-test-token')
  assert.deepEqual(events, ['auth:forbidden'])
  assert.ok(apiModule.loadSession())
})
test('401 clears session even with a non-JSON gateway response', async () => {
  apiModule.setToken('initial-test-token')
  apiModule.saveSession({ user: { id: 1 } })
  globalThis.fetch = async () => new Response('Unauthorized', { status: 401 })
  assert.equal((await apiModule.api.products()).code, 401)
  assert.equal(apiModule.getToken(), '')
  assert.equal(apiModule.loadSession(), null)
  assert.deepEqual(events, ['auth:expired'])
})
test('multipart keeps browser-generated boundary and real field names', async () => {
  const form = new FormData()
  form.append('file', new Blob(['test']), 'test.txt')
  form.append('knowledge_type', 'FAQ')
  globalThis.fetch = async (url, options) => {
    assert.equal(url.pathname, '/api/knowledge/upload')
    assert.equal(options.body, form)
    assert.equal(options.headers['Content-Type'], undefined)
    assert.equal(options.body.get('knowledge_type'), 'FAQ')
    return json(200)
  }
  assert.equal((await apiModule.api.knowledgeUpload(form)).code, 200)
})
test('SSE supports UTF-8 byte splits, CRLF, metadata, sources and DONE', async () => {
  globalThis.fetch = async () => stream('event: meta\r\ndata: {"intent":"FAQ"}\r\n\r\nevent: delta\r\ndata: {"text":"中文"}\r\n\r\nevent: delta\r\ndata: {"text":"回答"}\r\n\r\nevent: final\r\ndata: {"source_references":[{"title":"测试来源"}]}\r\n\r\ndata: [DONE]\r\n\r\n')
  const seen = []
  const result = await apiModule.chatStream({ message: 'test' }, (event) => seen.push(event))
  assert.equal(result.code, 200)
  assert.deepEqual(seen.map((item) => item.event), ['meta', 'delta', 'delta', 'final', 'done'])
  assert.equal(seen.filter((item) => item.event === 'delta').map((item) => item.data.text).join(''), '中文回答')
  assert.equal(apiModule.getToken(), 'renewed-test-token')
})
test('SSE final frame can end at EOF without a blank line', async () => {
  globalThis.fetch = async () => stream('event: delta\ndata: {"text":"ok"}\n\ndata: [DONE]', 4)
  const seen = []
  assert.equal((await apiModule.chatStream({}, (event) => seen.push(event))).code, 200)
  assert.equal(seen.at(-1).event, 'done')
})
test('SSE missing DONE reports interruption instead of completion', async () => {
  globalThis.fetch = async () => stream('event: delta\ndata: {"text":"partial"}\n\n')
  const seen = []
  assert.equal((await apiModule.chatStream({}, (event) => seen.push(event))).code, 500)
  assert.equal(seen.at(-1).event, 'error')
  assert.equal(seen.some((item) => item.event === 'done'), false)
})
test('1001 JSON fallback preserves the returned reply', async () => {
  globalThis.fetch = async () => json(1001, { reply: '服务暂时不可用，请稍后再试' })
  const seen = []
  assert.equal((await apiModule.chatStream({}, (event) => seen.push(event))).code, 1001)
  assert.equal(seen[0].data.reply, '服务暂时不可用，请稍后再试')
})
test('SSE error propagates business code and fallback reply', async () => {
  globalThis.fetch = async () => stream('event: error\ndata: {"code":1001,"reply":"兜底话术"}\n\ndata: [DONE]\n\n')
  const seen = []
  const result = await apiModule.chatStream({}, (event) => seen.push(event))
  assert.equal(result.code, 1001)
  assert.equal(seen[0].data.reply, '兜底话术')
  assert.equal(seen.at(-1).event, 'done')
})
