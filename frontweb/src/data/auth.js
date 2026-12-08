// 登录页快捷登录账号与前端页面权限（真实后端种子账号，backend/scripts/seed_data.py）

export const DEFAULT_PASSWORD = 'Test@1234'

// 真实后端的测试账号（backend/scripts/seed_data.py），登录页快捷登录用
export const LIVE_ACCOUNTS = [
  { username: 'wangjianguo', name: '王建国', title: '客户 · 钻石 · C4', initials: '王' },
  { username: 'chenxiulan', name: '陈秀兰', title: '客户 · 普通 · C1', initials: '陈' },
  { username: 'atong', name: '阿通', title: '客户 · 普通 · 未风评', initials: '阿' },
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
  'customer-service': ['customer', 'advisor', 'manager', 'risk', 'analyst', 'admin'],
  advisor: ['advisor', 'risk', 'admin'],
  risk: ['risk', 'admin'],
  analyst: ['advisor', 'manager', 'risk', 'analyst', 'admin'],
  // 风控专员也能进业务操作页（台账核对）：页面只做产品查询与可疑上报，申购转账后端会拒
  operator: ['advisor', 'manager', 'risk'],
  profile: ['customer', 'advisor', 'manager', 'risk', 'admin'],
  assessment: ['customer', 'advisor'],
  // OQ-54：客户可进工单中心查看本人名下工单（员工代录的同样可见）并对已驳回的重提
  workorders: ['customer', 'advisor', 'manager', 'risk', 'admin'],
  knowledge: ['admin'],
  'system-users': ['admin'],
  // graph.view 面向顾/风/管，graph.stats 另含客户经理，故客户经理也能进图谱页（页内只显示统计）
  graph: ['advisor', 'manager', 'risk', 'analyst', 'admin'],
  products: ['customer', 'advisor', 'manager', 'risk', 'analyst', 'admin'],
}
