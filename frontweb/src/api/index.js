// 统一 API 层。VITE_USE_MOCK=true 走本地 Mock；false 走真实后端。
// 页面只调用本文件的函数；两种模式返回值结构一致：{ code, message, data, trace_id }。
// HTTP 状态码只表示协议层结果，成败一律看响应体 code（业务码 1001–1005 的 HTTP 为 200）。

import { mockRequest, mockChatStream } from './mock/index.js'

export const API_BASE = import.meta.env.VITE_API_BASE_URL || '/api'
export const USE_MOCK = import.meta.env.VITE_USE_MOCK !== 'false'
export const TOKEN_KEY = 'jr_demo_token'
const TIMEOUT_MS = 15000
const STREAM_TIMEOUT_MS = 60000

export function getToken() {
  return sessionStorage.getItem(TOKEN_KEY) || ''
}

export function setToken(token) {
  if (token) sessionStorage.setItem(TOKEN_KEY, token)
  else sessionStorage.removeItem(TOKEN_KEY)
}

const SESSION_KEY = 'jr_demo_session'

// 真实后端的 Token 可能是不可解析的不透明串，因此把最小会话信息一起存进 sessionStorage。
// 登录态由 Token + 会话信息决定，Token 解析失败不再等于未登录；失效由 401 统一处理。
export function saveSession(session) {
  if (session) sessionStorage.setItem(SESSION_KEY, JSON.stringify(session))
  else sessionStorage.removeItem(SESSION_KEY)
}

export function loadSession() {
  try {
    return JSON.parse(sessionStorage.getItem(SESSION_KEY) || 'null')
  } catch (e) {
    return null
  }
}

export function clearSession() {
  sessionStorage.removeItem(SESSION_KEY)
  setToken('')
}

function localTrace() {
  return `tr-${Math.random().toString(16).slice(2, 10)}`
}

// 401 才清 Token 并跳登录；403 只提示，不跳转。
function notifyAuth(code) {
  if (code === 401) {
    clearSession()
    window.dispatchEvent(new CustomEvent('auth:expired'))
  }
}

function buildUrl(path, query) {
  const url = new URL(`${API_BASE}${path}`, window.location.origin)
  if (query) {
    Object.entries(query).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') url.searchParams.set(k, String(v))
    })
  }
  return url
}

/**
 * 通用请求。options:
 * - method / body / query
 * - headers：额外请求头
 * - idempotencyKey：写操作幂等键 → Idempotency-Key 请求头
 * - multipart：true 时 body 为 FormData，不设 Content-Type，让浏览器生成边界
 */
export async function request(path, options = {}) {
  const {
    method = 'GET', body, query, headers = {},
    idempotencyKey, multipart = false, timeoutMs = TIMEOUT_MS,
  } = options

  if (USE_MOCK) {
    const result = await mockRequest(path, { method, body, query, idempotencyKey })
    notifyAuth(result?.code)
    return result
  }

  const token = getToken()
  const h = { ...headers }
  if (!multipart) h['Content-Type'] = 'application/json; charset=utf-8'
  if (token) h.Authorization = `Bearer ${token}`
  if (idempotencyKey) h['Idempotency-Key'] = idempotencyKey

  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  let response
  try {
    response = await fetch(buildUrl(path, query), {
      method,
      headers: h,
      body: multipart ? body : (body === undefined ? undefined : JSON.stringify(body)),
      signal: controller.signal,
    })
  } catch (err) {
    const timeout = err?.name === 'AbortError'
    return {
      code: 500,
      message: timeout ? '请求超时，请稍后重试' : '网络异常，请稍后重试',
      data: null, trace_id: localTrace(), network_error: true,
    }
  } finally {
    clearTimeout(timer)
  }

  // 自动续期：响应头带新 Token 就替换本地 Token
  const renewed = response.headers.get('X-Renewed-Token')
  if (renewed) setToken(renewed)
  const serverTrace = response.headers.get('X-Trace-Id')

  let result
  try {
    result = await response.json()
  } catch {
    return { code: 500, message: '响应格式异常', data: null, trace_id: serverTrace || localTrace() }
  }
  if (!result || typeof result !== 'object') {
    return { code: 500, message: '响应格式异常', data: null, trace_id: serverTrace || localTrace() }
  }
  result.trace_id = result.trace_id || serverTrace || localTrace()
  if (response.status === 401 && result.code !== 401) result.code = 401
  notifyAuth(result.code)
  return result
}

/**
 * SSE 流式对话：POST /api/chat/stream，读 ReadableStream，按空行切分事件。
 * 消息与 Token 都在请求体/请求头里，不进 URL；不用 EventSource。
 * onEvent({ event, data })：event 为 meta / delta / final / error / done。
 */
export async function chatStream(payload, onEvent, signal) {
  if (USE_MOCK) return mockChatStream(payload, onEvent, signal)

  const token = getToken()
  const headers = { 'Content-Type': 'application/json; charset=utf-8' }
  if (token) headers.Authorization = `Bearer ${token}`

  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), STREAM_TIMEOUT_MS)
  const abort = () => controller.abort()
  signal?.addEventListener('abort', abort)

  try {
    const res = await fetch(buildUrl('/chat/stream'), {
      method: 'POST', headers, body: JSON.stringify(payload), signal: controller.signal,
    })
    const renewed = res.headers.get('X-Renewed-Token')
    if (renewed) setToken(renewed)

    if (!res.ok || !res.body) {
      let detail = null
      try { detail = await res.json() } catch (e) { /* 非 JSON 错误体 */ }
      const err = {
        code: detail?.code || res.status,
        message: detail?.message || '流式请求失败',
        trace_id: detail?.trace_id || res.headers.get('X-Trace-Id') || localTrace(),
      }
      notifyAuth(err.code)
      onEvent({ event: 'error', data: err })
      onEvent({ event: 'done', data: null })
      return err
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    let lastError = null

    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const chunks = buffer.split('\n\n')
      buffer = chunks.pop() || ''
      for (const chunk of chunks) {
        let event = 'message'
        let dataLine = ''
        for (const line of chunk.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim()
          else if (line.startsWith('data:')) dataLine += line.slice(5).trim()
        }
        if (!dataLine) continue
        if (dataLine === '[DONE]') {
          onEvent({ event: 'done', data: null })
          continue
        }
        try {
          const data = JSON.parse(dataLine)
          if (event === 'error') lastError = data
          onEvent({ event, data })
        } catch (e) {
          // 忽略不合法的 SSE 片段，不让单个坏包中断整条流
        }
      }
    }
    return lastError || { code: 200, message: 'stream done' }
  } catch (err) {
    const e = {
      code: err?.name === 'AbortError' ? 499 : 500,
      message: err?.name === 'AbortError' ? '已取消' : '网络异常，请稍后重试',
      trace_id: localTrace(),
    }
    onEvent({ event: 'error', data: e })
    onEvent({ event: 'done', data: null })
    return e
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}

// 登录：没有退出接口，退出只清前端 Token（见 1.4）
export const authApi = {
  login: (username, password) => request('/auth/login', { method: 'POST', body: { username, password } }),
}

export const api = {
  health: () => request('/health'),

  // 对话（2.2 / 2.3）
  chat: (payload) => request('/chat', { method: 'POST', body: payload }),
  chatStream,
  chatHistory: (sessionId, query) => request(`/chat/session/${encodeURIComponent(sessionId)}/history`, { query }),

  // 知识库（2.4）
  knowledgeList: (query) => request('/knowledge/list', { query }),
  knowledgeUpload: (formData) => request('/knowledge/upload', { method: 'POST', body: formData, multipart: true }),
  knowledgeDelete: (id) => request(`/knowledge/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  knowledgeSearch: ({ query, collection, top_k } = {}) => request('/knowledge/search', {
    method: 'POST', body: { query, collection, top_k },
  }),

  // 客户目录（用于归属筛选；服务端脱敏后下发）
  customers: (query) => request('/customer/list', { query }),

  // 画像与风评（2.5）
  profileCreate: (payload) => request('/profile/create', { method: 'POST', body: payload }),
  profile: (customerId, query) => request(`/profile/${encodeURIComponent(customerId)}`, { query }),
  profileUpdate: (customerId, payload) => request(`/profile/${encodeURIComponent(customerId)}`, { method: 'PUT', body: payload }),
  questionnaire: () => request('/risk/questionnaire'),
  assessment: (customerId, payload) => request(`/profile/${encodeURIComponent(customerId)}/assessment`, {
    method: 'POST', body: payload,
  }),
  assessmentHistory: (customerId) => request(`/profile/${encodeURIComponent(customerId)}/assessment/history`),
  suitabilityCheck: (payload) => request('/risk/suitability-check', { method: 'POST', body: payload }),

  // 产品（2.6）
  products: (query) => request('/product/list', { query }),
  product: (id) => request(`/product/${encodeURIComponent(id)}`),
  recommend: ({ customer_id, count } = {}) => request('/product/recommend', {
    method: 'POST', body: { customer_id, count },
  }),

  // 业务操作（2.7）：idempotencyKey 作为请求头传入
  purchase: (payload, idempotencyKey) => request('/operation/purchase', { method: 'POST', body: payload, idempotencyKey }),
  redeem: (payload, idempotencyKey) => request('/operation/redeem', { method: 'POST', body: payload, idempotencyKey }),
  transfer: (payload, idempotencyKey) => request('/operation/transfer', { method: 'POST', body: payload, idempotencyKey }),
  contact: (payload) => request('/operation/contact', { method: 'PUT', body: payload }),
  confirm: (payload) => request('/operation/confirm', { method: 'POST', body: payload }),
  transaction: (transactionNo) => request(`/operation/transaction/${encodeURIComponent(transactionNo)}`),

  // 风控（2.8）
  riskMonitor: (payload) => request('/risk/monitor', { method: 'POST', body: payload }),
  riskAlerts: (query) => request('/risk/alerts', { query }),
  riskAlert: (id) => request(`/risk/alert/${encodeURIComponent(id)}`),
  riskHandle: (id, { action, handle_result } = {}) => request(`/risk/alert/${encodeURIComponent(id)}/handle`, {
    method: 'PUT', body: { action, handle_result },
  }),

  // 工单（2.9）
  workorderCreate: (payload) => request('/workorder', { method: 'POST', body: payload }),
  workOrders: (query) => request('/workorder/list', { query }),
  workOrderUpdate: (id, payload) => request(`/workorder/${encodeURIComponent(id)}`, { method: 'PUT', body: payload }),

  // 图谱（2.10）
  graphStats: () => request('/graph/stats'),
  graphVisualization: (customerId) => request(`/graph/visualization/${encodeURIComponent(customerId)}`),
  recalculateConfidence: () => request('/admin/recalculate-confidence', { method: 'POST', body: {} }),

  // 通知（2.12）
  notifications: () => request('/notifications'),
}

export default api
