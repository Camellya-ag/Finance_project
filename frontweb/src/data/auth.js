// Mock JWT 认证与账号数据（FR-005 / NFR-11 / NFR-12）
// 演示身份快速切换默认关闭，只有 VITE_DEMO_SWITCH=true 才显示。

export const DEFAULT_PASSWORD = 'Test@1234'
export const DEMO_SWITCH = import.meta.env.VITE_DEMO_SWITCH === 'true'

export const ACCOUNTS = [
  { username: 'wangjg', password: DEFAULT_PASSWORD, role: 'customer', name: '王建国', title: '钻石VIP客户', initials: '王', customerId: 'A' },
  { username: 'chenxl', password: DEFAULT_PASSWORD, role: 'customer', name: '陈秀兰', title: '普通客户', initials: '陈', customerId: 'B' },
  { username: 'linxiao', password: DEFAULT_PASSWORD, role: 'advisor', name: '林晓', title: '理财顾问 · G02/G03', initials: '林', customerIds: ['A', 'B', 'F', 'G', 'H'] },
  { username: 'guming', password: DEFAULT_PASSWORD, role: 'advisor', name: '顾明', title: '理财顾问 · G02/G03', initials: '顾', customerIds: ['C', 'D', 'E'] },
  { username: 'zhoumin', password: DEFAULT_PASSWORD, role: 'manager', name: '周敏', title: '客户经理 · G04/G06', initials: '周', customerIds: ['A', 'B', 'F', 'G', 'H'] },
  { username: 'wuqian', password: DEFAULT_PASSWORD, role: 'manager', name: '吴倩', title: '客户经理 · G04/G06', initials: '吴', customerIds: ['C', 'D', 'E'] },
  { username: 'xutao', password: DEFAULT_PASSWORD, role: 'risk', name: '徐涛', title: '风控专员 · G12', initials: '徐' },
  { username: 'chenmo', password: DEFAULT_PASSWORD, role: 'analyst', name: '陈默', title: '经营分析 · G17', initials: '陈' },
  { username: 'admin', password: DEFAULT_PASSWORD, role: 'admin', name: '系统管理员', title: '管理员 · G16/G19/G28', initials: '管' },
]

// 真实后端的种子账号（backend/scripts/seed_data.py），登录页快捷登录用
export const LIVE_ACCOUNTS = [
  { username: 'customer_a', name: '王建国', title: '客户A · 钻石 · C4', initials: '王' },
  { username: 'customer_b', name: '陈秀兰', title: '客户B · 普通 · C1', initials: '陈' },
  { username: 'advisor_li', name: '李明哲', title: '理财顾问', initials: '李' },
  { username: 'advisor_zhou', name: '周雨桐', title: '理财顾问', initials: '周' },
  { username: 'manager_sun', name: '孙浩然', title: '客户经理', initials: '孙' },
  { username: 'manager_wu', name: '吴静怡', title: '客户经理', initials: '吴' },
  { username: 'risk_qian', name: '钱志远', title: '风控专员', initials: '钱' },
  { username: 'analyst_zhao', name: '赵思远', title: '内部员工 · 经营分析', initials: '赵' },
  { username: 'admin', name: '何建平', title: '管理员', initials: '何' },
]

// 前端可访问的页面权限（与需求分析 §3 演示角色表 + API 权限矩阵对齐）
export const ROUTE_ROLES = {
  dashboard: ['customer', 'advisor', 'manager', 'risk', 'analyst', 'admin'],
  'customer-service': import.meta.env.VITE_USE_MOCK !== 'false' ? ['customer', 'advisor'] : ['customer', 'advisor', 'manager', 'risk', 'analyst', 'admin'],
  advisor: ['advisor', 'risk', 'admin'],
  risk: ['risk', 'admin'],
  analyst: import.meta.env.VITE_USE_MOCK !== 'false' ? ['analyst', 'advisor', 'risk', 'admin'] : ['advisor', 'manager', 'risk', 'analyst', 'admin'],
  operator: ['advisor', 'manager'],
  profile: ['customer', 'advisor', 'manager', 'risk', 'admin'],
  assessment: ['customer', 'advisor'],
  workorders: ['advisor', 'manager', 'risk', 'admin'],
  knowledge: ['admin'],
  // 真实模式：graph.view 面向顾/风/管，graph.stats 另含客户经理，故客户经理也能进图谱页（页内只显示统计）
  graph: import.meta.env.VITE_USE_MOCK !== 'false' ? ['advisor', 'analyst', 'risk', 'admin'] : ['advisor', 'manager', 'risk', 'analyst', 'admin'],
  products: ['customer', 'advisor', 'manager', 'risk', 'analyst', 'admin'],
}

const b64url = (obj) => btoa(unescape(encodeURIComponent(JSON.stringify(obj))))
  .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')

const unb64url = (str) => {
  try {
    const pad = str.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((str.length + 3) % 4)
    return JSON.parse(decodeURIComponent(escape(atob(pad))))
  } catch {
    return null
  }
}

export function issueToken(user) {
  const header = b64url({ alg: 'HS256', typ: 'JWT' })
  const payload = b64url({
    user_id: user.username,
    username: user.name,
    user_type: user.role === 'customer' ? 'customer' : 'employee',
    employee_role: user.role === 'customer' ? undefined : user.role,
    customer_id: user.customerId,
    customer_level: user.title,
    iat: Math.floor(Date.now() / 1000),
    exp: Math.floor(Date.now() / 1000) + 24 * 3600,
  })
  return `${header}.${payload}.mock_signature_${b64url({ u: user.username }).slice(0, 12)}`
}

export function decodeToken(token) {
  if (!token || typeof token !== 'string') return null
  const parts = token.split('.')
  if (parts.length !== 3) return null
  const payload = unb64url(parts[1])
  if (!payload || !payload.exp || payload.exp * 1000 < Date.now()) return null
  return payload
}

export function authenticate(username, password) {
  return new Promise((resolve) => {
    setTimeout(() => {
      const account = ACCOUNTS.find((a) => a.username === username.trim().toLowerCase())
      if (!account || account.password !== password) {
        resolve({ code: 401, message: '用户名或密码错误，请重试', data: null, trace_id: `tr-${Math.random().toString(16).slice(2, 10)}` })
        return
      }
      const { password: _p, ...user } = account
      resolve({
        code: 200,
        message: '登录成功',
        data: { token: issueToken(user), user },
        trace_id: `tr-${Math.random().toString(16).slice(2, 10)}`,
      })
    }, 420)
  })
}

export const ERROR_CODES = {
  1001: '模型调用失败，已按降级策略返回兜底结果',
  1002: '检索无结果，请调整问题后重试',
  1003: '查询执行失败，请检查查询条件',
  1004: '触发风控规则，已进入核查流程',
  1005: '适当性不匹配，当前操作已被拦截',
  401: '登录状态已失效，请重新登录',
  403: '您无权执行该操作',
  400: '参数错误或状态流转非法',
  404: '资源不存在',
}
