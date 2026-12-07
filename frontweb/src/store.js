import { reactive } from 'vue'
import { ROUTE_ROLES } from './data/auth'
import {
  authApi, getToken, setToken, saveSession, loadSession, clearSession,
} from './api/index.js'
import { resolveSelfName } from './utils/chat.js'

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
  if (saved?.user && saved?.role) {
    return { token, user: saved.user, role: normalizeRole(saved.role), customerId: saved.customerId || '' }
  }
  clearSession()
  return emptySession()
}

const session = restoreSession()

export const store = reactive({
  token: session.token,
  user: session.user,
  role: session.role,
  customerId: session.customerId,
  toast: null,
  navCollapsed: false,
  maskedView: true,
  lastError: null,

  get isLoggedIn() {
    // 不解析 Token：真实后端返回不透明 Token，失效统一由 401 处理。
    return Boolean(this.token && this.user)
  },
  get currentRole() {
    const base = ROLES.find((r) => r.key === this.role) || ROLES[0]
    return this.user ? { ...base, user: this.user.name, tag: this.user.title, initials: this.user.initials } : base
  },
  get isStaff() {
    return this.isLoggedIn && this.role !== 'customer'
  },

  async login(username, password) {
    const res = await authApi.login(username, password)
    if (res.code !== 200) {
      this.lastError = { code: res.code, message: res.message, trace_id: res.trace_id }
      return { ok: false, message: res.message }
    }
    this.token = res.data.access_token || res.data.token
    const raw = res.data.user
    this.role = String(raw?.user_type).toUpperCase() === 'CUSTOMER'
      ? 'customer' : normalizeRole(raw?.employee_role || raw?.role)
    // 本人姓名取 real_name > display_name > username（API 1.5，台账 1）：
    // 顶栏、工作台欢迎语、头像首字、登录提示全部走这一个字段。
    const selfName = resolveSelfName(raw)
    this.user = {
      ...raw, name: selfName,
      title: raw.role || '客户', initials: selfName.slice(0, 1),
    }
    this.customerId = this.role === 'customer' ? raw.id : ''
    setToken(this.token)
    saveSession({ user: this.user, role: this.role, customerId: this.customerId })
    this.lastError = null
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

  can(routeName) {
    const allowed = ROUTE_ROLES[routeName]
    return !allowed || allowed.includes(this.role)
  },

  notify(message, type = 'success') {
    this.toast = { message, type, id: Date.now() }
    setTimeout(() => {
      if (this.toast && this.toast.message === message) this.toast = null
    }, 3200)
  },
})
