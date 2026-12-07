// 页面只调用此 API 层；统一返回 { code, message, data, trace_id }。
export const API_BASE = import.meta.env.VITE_API_BASE_URL || '/api'
export const TOKEN_KEY = 'jr_demo_token'
const SESSION_KEY = 'jr_demo_session'
const TIMEOUT_MS = 15000
const STREAM_TIMEOUT_MS = 60000

export function getToken() { return sessionStorage.getItem(TOKEN_KEY) || '' }
export function setToken(token) {
  if (token) sessionStorage.setItem(TOKEN_KEY, token)
  else sessionStorage.removeItem(TOKEN_KEY)
}
export function saveSession(session) {
  if (session) sessionStorage.setItem(SESSION_KEY, JSON.stringify(session))
  else sessionStorage.removeItem(SESSION_KEY)
}
export function loadSession() {
  try { return JSON.parse(sessionStorage.getItem(SESSION_KEY) || 'null') } catch { return null }
}
export function clearSession() {
  sessionStorage.removeItem(SESSION_KEY)
  setToken('')
}
function localTrace() { return `tr-${Math.random().toString(16).slice(2, 10)}` }
function notifyAuth(code) {
  if (code === 401) {
    clearSession()
    window.dispatchEvent(new CustomEvent('auth:expired'))
  } else if (code === 403) {
    window.dispatchEvent(new CustomEvent('auth:forbidden'))
  }
}
function buildUrl(path, query) {
  const url = new URL(`${API_BASE}${path}`, window.location.origin)
  for (const [key, value] of Object.entries(query || {})) {
    if (value !== undefined && value !== null && value !== '') url.searchParams.set(key, String(value))
  }
  return url
}

export async function request(path, options = {}) {
  const { method = 'GET', body, query, headers = {}, idempotencyKey, multipart = false, timeoutMs = TIMEOUT_MS, silent403 = false } = options
  // silent403：调用方自己消化 403（如客户列表接口按契约静默降级），不触发全局"无权操作"弹窗
  const authNotify = (code) => { if (!(silent403 && code === 403)) notifyAuth(code) }
  const h = { ...headers }
  if (!multipart) h['Content-Type'] = 'application/json; charset=utf-8'
  if (getToken()) h.Authorization = `Bearer ${getToken()}`
  if (idempotencyKey) h['Idempotency-Key'] = idempotencyKey
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const response = await fetch(buildUrl(path, query), {
      method, headers: h,
      body: multipart ? body : (body === undefined ? undefined : JSON.stringify(body)),
      signal: controller.signal,
    })
    const renewed = response.headers.get('X-Renewed-Token')
    if (renewed) setToken(renewed)
    const serverTrace = response.headers.get('X-Trace-Id')
    // 代理返回非 JSON 时也处理认证状态；403 始终保留登录态。
    if (response.status === 401 || response.status === 403) authNotify(response.status)
    let result
    try { result = await response.json() } catch (err) {
      if (controller.signal.aborted) throw err
      return { code: response.status >= 400 ? response.status : 500, message: '响应格式异常', data: null, trace_id: serverTrace || localTrace() }
    }
    if (!result || typeof result !== 'object' || !Number.isInteger(result.code)) {
      return { code: response.status >= 400 ? response.status : 500, message: '响应格式异常', data: null, trace_id: serverTrace || localTrace() }
    }
    result.trace_id = result.trace_id || serverTrace || localTrace()
    if (response.status === 401 || response.status === 403) result.code = response.status
    else authNotify(result.code)
    return result
  } catch (err) {
    return {
      code: 500, message: err?.name === 'AbortError' ? '请求超时，请稍后重试' : '网络异常，请稍后重试',
      data: null, trace_id: localTrace(), network_error: true,
    }
  } finally { clearTimeout(timer) }
}

// POST + fetch 读流：兼容 CRLF、UTF-8 跨包和半帧，收到 [DONE] 才算正常结束。
export async function chatStream(payload, onEvent, signal) {
  const headers = { 'Content-Type': 'application/json; charset=utf-8' }
  if (getToken()) headers.Authorization = `Bearer ${getToken()}`
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), STREAM_TIMEOUT_MS)
  const abort = () => controller.abort()
  signal?.addEventListener('abort', abort)
  if (signal?.aborted) controller.abort()
  try {
    const res = await fetch(buildUrl('/chat/stream'), {
      method: 'POST', headers, body: JSON.stringify(payload), signal: controller.signal,
    })
    const renewed = res.headers.get('X-Renewed-Token')
    if (renewed) setToken(renewed)
    if (!res.ok || !res.body || !res.headers.get('Content-Type')?.includes('text/event-stream')) {
      let detail = null
      try { detail = await res.json() } catch { /* 网关可能没有 JSON 错误体 */ }
      const err = {
        code: [401, 403].includes(res.status) ? res.status : (detail?.code || 500),
        message: detail?.message || '流式请求失败', reply: detail?.data?.reply,
        trace_id: detail?.trace_id || res.headers.get('X-Trace-Id') || localTrace(),
      }
      notifyAuth(err.code)
      onEvent({ event: 'error', data: err })
      return err
    }
    const reader = res.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    let lastError = null
    let completed = false
    function dispatch(frame) {
      let event = 'message'
      const dataLines = []
      for (const line of frame.split(/\r?\n/)) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''))
      }
      if (!dataLines.length) return
      const text = dataLines.join('\n')
      if (text === '[DONE]') {
        completed = true
        onEvent({ event: 'done', data: null })
        return
      }
      const data = JSON.parse(text)
      if (event === 'error') { lastError = data; notifyAuth(data.code) }
      onEvent({ event, data })
    }
    try {
      while (!completed) {
        const { done, value } = await reader.read()
        buffer += done ? decoder.decode() : decoder.decode(value, { stream: true })
        let boundary
        while (!completed && (boundary = /\r?\n\r?\n/.exec(buffer))) {
          const frame = buffer.slice(0, boundary.index)
          buffer = buffer.slice(boundary.index + boundary[0].length)
          dispatch(frame)
        }
        if (done) {
          if (!completed && buffer.trim()) dispatch(buffer)
          break
        }
      }
      if (!completed) throw new Error('回答连接中断')
      return lastError || { code: 200, message: 'stream done' }
    } finally {
      await reader.cancel().catch(() => {})
      reader.releaseLock()
    }
  } catch (err) {
    const result = {
      code: err?.name === 'AbortError' ? 499 : 500,
      message: err?.name === 'AbortError' ? (signal?.aborted ? '已取消' : '回答超时，请稍后重试') : '回答连接异常，请恢复历史或重试',
      trace_id: localTrace(),
    }
    onEvent({ event: 'error', data: result })
    return result
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}

export const authApi = {
  login: (username, password) => request('/auth/login', { method: 'POST', body: { username, password } }),
}
export const api = {
  health: () => request('/health'),
  chat: (payload) => request('/chat', { method: 'POST', body: payload }),
  chatStream,
  chatHistory: (sessionId, query) => request(`/chat/session/${encodeURIComponent(sessionId)}/history`, { query }),
  // 会话管理与调用链路（API 2.14，OQ-42）
  chatSessions: (query) => request('/chat/sessions', { query }),
  chatSessionRename: (sessionId, title) => request(`/chat/sessions/${encodeURIComponent(sessionId)}`, { method: 'PATCH', body: { title } }),
  chatSessionDelete: (sessionId) => request(`/chat/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' }),
  chatTrace: (traceId) => request(`/chat/trace/${encodeURIComponent(traceId)}`),
  knowledgeList: (query) => request('/knowledge/list', { query }),
  knowledgeUpload: (formData) => request('/knowledge/upload', { method: 'POST', body: formData, multipart: true, timeoutMs: 120000 }),
  knowledgeDelete: (id) => request(`/knowledge/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  knowledgeSearch: ({ query, collection, top_k } = {}) => request('/knowledge/search', { method: 'POST', body: { query, collection, top_k } }),
  customers: (query) => request('/customer/list', { query, silent403: true }),
  profileCreate: (payload) => request('/profile/create', { method: 'POST', body: payload }),
  profile: (customerId, query) => request(`/profile/${encodeURIComponent(customerId)}`, { query }),
  profileUpdate: (customerId, payload) => request(`/profile/${encodeURIComponent(customerId)}`, { method: 'PUT', body: payload }),
  questionnaire: () => request('/risk/questionnaire'),
  assessment: (customerId, payload) => request(`/profile/${encodeURIComponent(customerId)}/assessment`, { method: 'POST', body: payload }),
  assessmentHistory: (customerId) => request(`/profile/${encodeURIComponent(customerId)}/assessment/history`),
  suitabilityCheck: (payload) => request('/risk/suitability-check', { method: 'POST', body: payload }),
  products: (query) => request('/product/list', { query }),
  product: (id) => request(`/product/${encodeURIComponent(id)}`),
  recommend: ({ customer_id, count } = {}) => request('/product/recommend', { method: 'POST', body: { customer_id, count } }),
  purchase: (payload, idempotencyKey) => request('/operation/purchase', { method: 'POST', body: payload, idempotencyKey }),
  redeem: (payload, idempotencyKey) => request('/operation/redeem', { method: 'POST', body: payload, idempotencyKey }),
  transfer: (payload, idempotencyKey) => request('/operation/transfer', { method: 'POST', body: payload, idempotencyKey }),
  contact: (payload) => request('/operation/contact', { method: 'PUT', body: payload }),
  confirm: (payload) => request('/operation/confirm', { method: 'POST', body: payload }),
  transaction: (transactionNo) => request(`/operation/transaction/${encodeURIComponent(transactionNo)}`),
  riskMonitor: (payload) => request('/risk/monitor', { method: 'POST', body: payload }),
  riskAlerts: (query) => request('/risk/alerts', { query }),
  riskAlert: (id) => request(`/risk/alert/${encodeURIComponent(id)}`),
  riskHandle: (id, { action, handle_result } = {}) => request(`/risk/alert/${encodeURIComponent(id)}/handle`, { method: 'PUT', body: { action, handle_result } }),
  workorderCreate: (payload) => request('/workorder', { method: 'POST', body: payload }),
  workOrders: (query) => request('/workorder/list', { query }),
  workOrderUpdate: (id, payload) => request(`/workorder/${encodeURIComponent(id)}`, { method: 'PUT', body: payload }),
  graphStats: () => request('/graph/stats'),
  graphVisualization: (customerId) => request(`/graph/visualization/${encodeURIComponent(customerId)}`),
  recalculateConfidence: () => request('/admin/recalculate-confidence', { method: 'POST', body: {} }),
  notifications: () => request('/notifications'),
  // 追加（D7 前端轮询）：带 since 增量拉取本人通知（API 2.12）
  notificationsSince: (since) => request('/notifications', { query: since ? { since } : {} }),
  // 用户与角色管理（API 2.13，仅管理员）
  adminUsers: (query) => request('/admin/users', { query }),
  adminUserRoles: (userId, roleIds) => request(`/admin/users/${encodeURIComponent(userId)}/roles`, { method: 'PUT', body: { role_ids: roleIds } }),
  adminRoles: () => request('/admin/roles'),
  adminRoleCreate: (payload) => request('/admin/roles', { method: 'POST', body: payload }),
  adminRoleUpdate: (roleId, payload) => request(`/admin/roles/${encodeURIComponent(roleId)}`, { method: 'PATCH', body: payload }),
  adminRolePermissions: (roleId, permissionIds) => request(`/admin/roles/${encodeURIComponent(roleId)}/permissions`, { method: 'PUT', body: { permission_ids: permissionIds } }),
  adminPermissions: () => request('/admin/permissions'),
}
export default api
