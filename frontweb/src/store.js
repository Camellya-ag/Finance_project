import { reactive } from 'vue'
import { ACCOUNTS, ROUTE_ROLES, DEMO_SWITCH, decodeToken, issueToken } from './data/auth'
import {
  authApi, getToken, setToken, saveSession, loadSession, clearSession, USE_MOCK,
} from './api/index.js'
import { customers, initialAlerts } from './data/mock.js'
import { addOneYear, requestId, traceId, nowText, nextSerial, digest } from './utils/common.js'

export const ROLES = [
  { key: 'customer', label: '客户', user: '王建国' },
  { key: 'advisor', label: '理财顾问', user: '林晓' },
  { key: 'manager', label: '客户经理', user: '周敏' },
  { key: 'risk', label: '风控专员', user: '徐涛' },
  { key: 'analyst', label: '内部员工', user: '陈默' },
  { key: 'admin', label: '管理员', user: '系统管理员' },
]

function emptySession() { return { token: '', user: null, role: '', customerId: '' } }

// 真实后端可能返回中文角色名或 employee_role；统一收敛为前端路由键。
function normalizeRole(raw) {
  const map = {
    管理员: 'admin', 理财顾问: 'advisor', 客户经理: 'manager', 风控专员: 'risk',
    经营分析: 'analyst', 内部员工: 'analyst', 客户: 'customer',
  }
  return map[raw] || raw || ''
}

function restoreSession() {
  const token = getToken()
  if (!token) {
    clearSession()
    return emptySession()
  }
  const saved = loadSession()
  const payload = decodeToken(token)
  if (saved?.user && saved?.role && saved.mock === USE_MOCK) {
    return { token, user: saved.user, role: normalizeRole(saved.role), customerId: saved.customerId || (USE_MOCK ? 'A' : '') }
  }
  if (!USE_MOCK || !payload) {
    clearSession()
    return emptySession()
  }
  const account = ACCOUNTS.find((a) => a.username === payload.user_id)
  if (!account) return emptySession()
  const { password: _p, ...user } = account
  return { token, user, role: user.role, customerId: user.customerId || user.customerIds?.[0] || 'A' }
}

const session = restoreSession()

// 按 customerId 预置问卷结果与画像研判结果
function seedAssessments() {
  const map = {}
  customers.forEach((c) => {
    map[c.id] = {
      customerId: c.id,
      requestId: `seed-${c.id}`,
      answers: { ...c.answers },
      rawScore: c.rawScore,
      questionnaireScore: c.questionnaireScore,
      questionnaireCode: c.questionnaireCode,
      profileScore: c.profileScore,
      profileCode: c.profileCode,
      formalCode: c.formalCode,
      needManualReview: c.needManualReview,
      validUntil: c.validUntil,
      ruleVersion: 'SUIT-V2024.06',
      createdAt: '2026-06-20 10:00:00',
      traceId: `tr-seed-${c.id}`,
    }
  })
  return map
}

export const store = reactive({
  token: session.token,
  user: session.user,
  role: session.role,
  customerId: session.customerId,
  toast: null,
  navCollapsed: false,
  maskedView: true,
  lastError: null,
  demoSwitch: USE_MOCK && DEMO_SWITCH,
  // 客户目录尚未上线；真实模式不提供演示目录。
  customerDirectory: USE_MOCK ? [...customers] : [],
  assessments: USE_MOCK ? seedAssessments() : {},
  assessmentRequestIds: new Set(),
  auditLogs: [],
  events: [],
  confirmations: new Map(),
  idempotency: new Map(),
  suspiciousSessions: new Map(),

  get isLoggedIn() {
    // 不解析 Token：真实后端可能返回不透明 Token，失效统一由 401 处理。
    return Boolean(this.token && this.user)
  },
  get currentRole() {
    const base = ROLES.find((r) => r.key === this.role) || ROLES[0]
    return this.user ? { ...base, user: this.user.name, tag: this.user.title, initials: this.user.initials } : base
  },
  get isStaff() {
    return this.isLoggedIn && this.role !== 'customer'
  },
  get ownedCustomerIds() {
    if (!this.isLoggedIn) return []
    if (this.role === 'customer') return [this.customerId]
    if (this.user?.customerIds) return this.user.customerIds
    return this.customerDirectory.map((c) => c.id)
  },
  get visibleCustomers() {
    return this.customerDirectory.filter((c) => this.ownedCustomerIds.includes(c.id))
  },
  get currentAssessment() {
    return this.assessments[this.customerId] || null
  },
  // 已确认的待核查线索：可疑上报的前置条件（FR-603）
  get confirmedAlerts() {
    return initialAlerts.filter((a) => a.status === 'confirmed')
  },

  async login(username, password) {
    const res = await authApi.login(username, password)
    if (res.code !== 200) {
      this.lastError = { code: res.code, message: res.message, trace_id: res.trace_id }
      return { ok: false, message: res.message }
    }
    // 真实后端返回 access_token，Mock 返回 token
    this.token = res.data.access_token || res.data.token
    const raw = res.data.user
    this.role = String(raw?.user_type).toUpperCase() === 'CUSTOMER'
      ? 'customer' : normalizeRole(raw?.employee_role || raw?.role)
    this.user = USE_MOCK ? raw : {
      ...raw, name: raw.display_name || raw.username,
      title: raw.role || '客户', initials: (raw.display_name || raw.username || '').slice(0, 1),
    }
    this.customerId = USE_MOCK
      ? (raw.customerId || raw.customerIds?.[0] || 'A')
      : (this.role === 'customer' ? raw.id : '')
    setToken(this.token)
    saveSession({ user: this.user, role: this.role, customerId: this.customerId, mock: USE_MOCK })
    this.lastError = null
    this.recordAudit('login', { username }, `登录成功 ${this.user.name}`)
    this.notify(`登录成功，欢迎回来 · ${this.user.name}`)
    return { ok: true }
  },

  logout(reason = '') {
    this.token = ''
    this.user = null
    this.role = ''
    this.customerId = ''
    clearSession() // 没有退出接口，退出只清前端会话（API 1.4）
    if (reason) this.notify(reason, 'error')
  },

  // 后端不提供免密切换：仅 Mock 模式 + 演示开关开启时可用；真实后端换角色必须重新登录
  switchRole(key) {
    if (!USE_MOCK || !this.demoSwitch) {
      this.notify(USE_MOCK ? '演示身份切换已关闭：身份只取自已验证的 Token' : '对接真实后端后不能切换身份，请退出后重新登录', 'error')
      return
    }
    const account = ACCOUNTS.find((a) => a.role === key)
    if (!account || !this.isLoggedIn) return
    const { password: _p, ...user } = account
    this.user = user
    this.role = key
    this.customerId = user.customerId || user.customerIds?.[0] || 'A'
    this.token = issueToken(user)
    setToken(this.token)
    saveSession({ user, role: key, customerId: this.customerId, mock: USE_MOCK })
    this.notify(`【仅演示】已切换身份：${this.currentRole.label} · ${user.name}`)
  },
  setRole(key) { this.switchRole(key) },

  can(routeName) {
    const allowed = ROUTE_ROLES[routeName]
    return !allowed || allowed.includes(this.role)
  },

  canOperate(customerId) {
    if (!this.isLoggedIn) return false
    return this.ownedCustomerIds.includes(customerId)
  },

  checkPermission(action, PERMISSIONS) {
    const allowed = PERMISSIONS[action]
    if (allowed && this.isLoggedIn && !allowed.includes(this.role)) {
      const err = { code: 403, message: '您无权执行该操作（403）', trace_id: traceId() }
      this.lastError = err
      this.recordAudit('permission_denied', { action }, err.message, '403')
      this.notify(err.message, 'error')
      return err
    }
    return null
  },

  // 客户归属校验（NFR-12 / DR-07），失败写审计
  checkOwnership(customerId) {
    if (this.canOperate(customerId)) return null
    const err = { code: 403, message: `当前身份无权操作客户 ${customerId}（非名下客户）`, trace_id: traceId() }
    this.lastError = err
    this.recordAudit('permission_denied', { customerId }, err.message, '403')
    this.notify(err.message, 'error')
    return err
  },

  saveAssessment(result, customerId = this.customerId) {
    const rid = result.requestId || requestId()
    if (this.assessmentRequestIds.has(rid)) {
      return { ...this.assessments[customerId], deduped: true }
    }
    this.assessmentRequestIds.add(rid)
    const validUntil = addOneYear()
    const record = {
      customerId,
      requestId: rid,
      answers: { ...result.answers },
      rawScore: result.raw,
      questionnaireScore: result.score,
      questionnaireCode: result.code,
      profileScore: result.profileScore ?? this.assessments[customerId]?.profileScore ?? 0,
      profileCode: result.profileCode ?? this.assessments[customerId]?.profileCode ?? '',
      formalCode: result.formalCode ?? result.code,
      needManualReview: Boolean(result.needManualReview),
      validUntil,
      ruleVersion: 'SUIT-V2024.06',
      createdAt: nowText(),
      traceId: traceId(),
    }
    this.assessments[customerId] = record
    this.publishEvent('profile_update', { customer_id: customerId, risk_level: record.formalCode, profile_version: 2 })
    this.recordAudit('assessment_submit', { customerId, score: result.score, code: record.formalCode }, '风评提交成功，画像缓存已失效')
    this.notify(`风评完成：${record.formalCode} · ${record.questionnaireScore} 分 · 有效期至 ${validUntil}`)
    return record
  },

  publishEvent(type, payload) {
    const item = { time: new Date().toLocaleTimeString('zh-CN', { hour12: false }), event: type, payload, trace_id: traceId() }
    this.events.unshift(item)
    return item
  },

  recordAudit(action, params, result, code = '200') {
    const log = {
      id: nextSerial('AUD'),
      time: nowText(),
      actor: this.user?.name || 'system',
      role: this.role || 'system',
      action,
      params: JSON.stringify(params).replace(/1[3-9]\d{9}/g, (m) => `${m.slice(0, 3)}****${m.slice(-4)}`),
      result,
      code,
      trace_id: traceId(),
    }
    this.auditLogs.unshift(log)
    return log
  },

  registerIdempotency(key) {
    if (this.idempotency.has(key)) return { duplicate: true, value: this.idempotency.get(key) }
    const reserved = { status: 'processing', serial: nextSerial('TXN') }
    this.idempotency.set(key, reserved)
    return { duplicate: false, value: reserved, key }
  },
  completeIdempotency(key, value) {
    this.idempotency.set(key, { ...this.idempotency.get(key), ...value, status: 'done' })
  },

  registerConfirmation(intent, customerId, product, amount, operator, ttlMs) {
    const payload = { intent, customerId, product, amount }
    const token = digest({ ...payload, operator, nonce: traceId() })
    const record = {
      token, operator, customerId, ...payload,
      summary: digest(payload),
      createdAt: Date.now(),
      expiresAt: Date.now() + ttlMs,
    }
    this.confirmations.set(token, record)
    return record
  },
  validateConfirmation(token, payload, operator) {
    const rec = this.confirmations.get(token)
    if (!rec) return { ok: false, reason: '未找到待确认记录，请重新发起' }
    if (Date.now() > rec.expiresAt) return { ok: false, reason: '确认已超时（5 分钟），请重新发起' }
    if (rec.operator !== operator) return { ok: false, reason: '换人确认无效，请由原经办人重新发起' }
    if (rec.summary !== digest(payload)) return { ok: false, reason: '参数已被修改，请重新发起确认' }
    this.confirmations.delete(token)
    return { ok: true, record: rec }
  },

  notify(message, type = 'success') {
    this.toast = { message, type, id: Date.now() }
    setTimeout(() => {
      if (this.toast && this.toast.message === message) this.toast = null
    }, 3200)
  },
})

export const PERMISSIONS = {
  purchase: ['advisor'],
  redeem: ['advisor'],
  transfer: ['manager'],
  risk_reassess: ['advisor'],
  info_update: ['manager'],
  product_query: ['advisor'],
  suspicious_report: ['risk'],
  workorder_create: ['manager'],
}

export const THRESHOLDS = {
  purchaseConfirm: 10000,
  transferConfirm: 50000,
  redeemConfirm: 10000,
  ragFaq: 0.75,
  ragDefault: 0.7,
}
