import { createRouter, createWebHashHistory } from 'vue-router'
import { store } from '../store'
import { ROUTE_ROLES } from '../data/auth'
import { USE_MOCK } from '../api/index.js'

const routes = [
  { path: '/login', name: 'login', component: () => import('../views/LoginView.vue'), meta: { public: true, title: '登录' } },
  { path: '/', redirect: '/dashboard' },
  {
    path: '/dashboard',
    name: 'dashboard',
    component: () => USE_MOCK ? import('../views/DashboardView.vue') : import('../views/LiveDashboardView.vue'),
    meta: { title: '工作台', group: '总览', roles: ROUTE_ROLES.dashboard },
  },
  {
    path: '/customer-service',
    name: 'customer-service',
    component: () => import('../views/CustomerServiceView.vue'),
    meta: { title: '智能客服 Agent', group: 'Agent 工作台', roles: ROUTE_ROLES['customer-service'] },
  },
  {
    path: '/advisor',
    name: 'advisor',
    component: () => USE_MOCK ? import('../views/AdvisorView.vue') : import('../views/LiveAdvisorView.vue'),
    meta: { title: '投顾助手 Agent', group: 'Agent 工作台', roles: ROUTE_ROLES.advisor },
  },
  {
    path: '/risk',
    name: 'risk',
    component: () => USE_MOCK ? import('../views/RiskView.vue') : import('../views/UnavailableView.vue'),
    meta: { title: '风控监测 Agent', group: 'Agent 工作台', roles: ROUTE_ROLES.risk },
  },
  {
    path: '/analyst',
    name: 'analyst',
    component: () => USE_MOCK ? import('../views/AnalystView.vue') : import('../views/LiveAnalystView.vue'),
    meta: { title: '数据分析 Agent', group: 'Agent 工作台', roles: ROUTE_ROLES.analyst },
  },
  {
    path: '/operator',
    name: 'operator',
    component: () => USE_MOCK ? import('../views/OperatorView.vue') : import('../views/LiveOperatorView.vue'),
    meta: { title: '业务操作 Agent', group: 'Agent 工作台', roles: ROUTE_ROLES.operator },
  },
  {
    path: '/profile',
    name: 'profile',
    component: () => USE_MOCK ? import('../views/ProfileView.vue') : import('../views/LiveProfileView.vue'),
    meta: { title: '客户画像', group: '业务对象', roles: ROUTE_ROLES.profile },
  },
  {
    path: '/assessment',
    name: 'assessment',
    component: () => USE_MOCK ? import('../views/AssessmentView.vue') : import('../views/LiveAssessmentView.vue'),
    meta: { title: '风险测评问卷', group: '业务对象', roles: ROUTE_ROLES.assessment },
  },
  {
    path: '/graph',
    name: 'graph',
    component: () => USE_MOCK ? import('../views/GraphView.vue') : import('../views/LiveGraphView.vue'),
    meta: { title: '知识图谱', group: '业务对象', roles: ROUTE_ROLES.graph },
  },
  {
    path: '/workorders',
    name: 'workorders',
    component: () => USE_MOCK ? import('../views/WorkOrderView.vue') : import('../views/LiveWorkOrderView.vue'),
    meta: { title: '工单中心', group: '运营管理', roles: ROUTE_ROLES.workorders },
  },
  {
    path: '/knowledge',
    name: 'knowledge',
    component: () => USE_MOCK ? import('../views/KnowledgeView.vue') : import('../views/LiveKnowledgeView.vue'),
    meta: { title: '知识库管理', group: '运营管理', roles: ROUTE_ROLES.knowledge },
  },
  { path: '/products', name: 'products', component: () => import('../views/ProductsView.vue'), meta: { title: '产品目录与适当性检查', group: '业务对象', roles: ROUTE_ROLES.products } },
  { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
})

// 路由守卫：未登录 → 401 回登录页；越权 → 403 回工作台
router.beforeEach((to) => {
  if (to.meta.public) {
    if (to.name === 'login' && store.isLoggedIn) return { name: 'dashboard' }
    return true
  }
  if (!store.isLoggedIn) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.meta.roles && !to.meta.roles.includes(store.role)) {
    store.notify('您无权访问该页面（403）', 'error')
    return { name: 'dashboard' }
  }
  return true
})

export default router
