<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  LayoutDashboard, Headset, Sparkles, ShieldAlert, Database,
  ArrowLeftRight, UsersRound, ChevronsLeft, ChevronsRight, Bell,
  CheckCircle2, ChevronRight, Bot, ClipboardList, BookOpen, Network,
  LogOut, CircleAlert, ClipboardCheck,
} from 'lucide-vue-next'
import { store, ROLES } from './store'
import { USE_MOCK } from './api/index.js'

const route = useRoute()
const router = useRouter()

const navGroups = [
  { label: '总览', items: [{ path: '/dashboard', name: 'dashboard', label: '工作台', icon: LayoutDashboard }] },
  {
    label: 'Agent 工作台',
    items: [
      { path: '/customer-service', name: 'customer-service', label: '智能客服 Agent', icon: Headset },
      { path: '/advisor', name: 'advisor', label: '投顾助手 Agent', icon: Sparkles },
      { path: '/risk', name: 'risk', label: '风控监测 Agent', icon: ShieldAlert, badge: USE_MOCK ? '3' : '' },
      { path: '/analyst', name: 'analyst', label: '数据分析 Agent', icon: Database },
      { path: '/operator', name: 'operator', label: '业务操作 Agent', icon: ArrowLeftRight },
    ],
  },
  {
    label: '业务对象',
    items: [
      ...(!USE_MOCK ? [{ path: '/products', name: 'products', label: '产品目录与适当性', icon: BookOpen }] : []),
      { path: '/profile', name: 'profile', label: '客户画像', icon: UsersRound },
      { path: '/assessment', name: 'assessment', label: '风险测评问卷', icon: ClipboardCheck },
      { path: '/graph', name: 'graph', label: '知识图谱', icon: Network },
    ],
  },
  {
    label: '运营管理',
    items: [
      { path: '/workorders', name: 'workorders', label: '工单中心', icon: ClipboardList },
      { path: '/knowledge', name: 'knowledge', label: '知识库管理', icon: BookOpen },
    ],
  },
]

const visibleGroups = computed(() => navGroups
  .map((g) => ({ ...g, items: g.items.filter((i) => store.can(i.name)) }))
  .filter((g) => g.items.length > 0))

const currentTitle = computed(() => route.meta.title || '工作台')
const currentGroup = computed(() => route.meta.group || '总览')



function logout() {
  store.logout()
  router.push({ name: 'login' })
}
</script>

<template>
  <div v-if="!store.isLoggedIn" class="auth-view"><router-view /></div>

  <div v-else class="app-shell">
    <aside class="sidebar" :class="{ collapsed: store.navCollapsed }">
      <div class="brand">
        <div class="brand-mark"><Bot :size="20" /></div>
        <div v-if="!store.navCollapsed">
          <div class="brand-name">智能财富管家</div>
          <div class="brand-sub">WEALTH STEWARD · DEMO</div>
        </div>
      </div>

      <nav class="sidebar-nav">
        <template v-for="group in visibleGroups" :key="group.label">
          <div v-if="!store.navCollapsed" class="nav-group">{{ group.label }}</div>
          <div v-else style="height: 10px"></div>
          <a
            v-for="item in group.items"
            :key="item.path"
            href="javascript:;"
            class="nav-item"
            :class="{ active: route.path === item.path }"
            :title="item.label"
            @click="router.push(item.path)"
          >
            <span class="nav-icon"><component :is="item.icon" :size="17" /></span>
            <span v-if="!store.navCollapsed" class="nav-label">{{ item.label }}</span>
            <span v-if="item.badge && !store.navCollapsed" class="nav-count">{{ item.badge }}</span>
          </a>
        </template>
      </nav>

      <div class="sidebar-footer">
        <div class="env-badge">
          <span class="dot"></span>
          <span v-if="!store.navCollapsed">{{ USE_MOCK ? 'Mock 环境 · v1.0 原型' : '已连接后端' }}</span>
        </div>
      </div>
    </aside>

    <div class="main-area">
      <header class="topbar">
        <div class="breadcrumb">
          <span>{{ currentGroup }}</span>
          <ChevronRight :size="13" />
          <strong>{{ currentTitle }}</strong>
        </div>
        <div class="topbar-right">
          <button class="icon-btn" title="收起/展开导航" @click="store.navCollapsed = !store.navCollapsed">
            <ChevronsLeft v-if="!store.navCollapsed" :size="16" />
            <ChevronsRight v-else :size="16" />
          </button>
          <div v-if="store.demoSwitch" class="role-switch" title="仅演示：默认关闭，配置 VITE_DEMO_SWITCH=true 才显示">
            <label>仅演示身份</label>
            <select :value="store.role" @change="store.switchRole($event.target.value)">
              <option v-for="r in ROLES" :key="r.key" :value="r.key">{{ r.label }} · {{ r.user }}</option>
            </select>
          </div>
          <button v-if="USE_MOCK" class="icon-btn" title="通知" @click="store.notify('当前有 3 条待处理预警')">
            <Bell :size="16" /><span class="badge-dot"></span>
          </button>
          <div class="user-block">
            <div class="avatar" :title="store.user?.name">{{ store.currentRole.initials }}</div>
            <div class="user-meta">
              <b>{{ store.user?.name }}</b>
              <small>{{ store.currentRole.tag }}</small>
            </div>
          </div>
          <button class="icon-btn" title="退出登录" @click="logout"><LogOut :size="16" /></button>
        </div>
      </header>

      <main class="page-content">
        <router-view />
      </main>
    </div>

    <transition name="fade">
      <div v-if="store.toast" class="toast" :key="store.toast.id" :class="store.toast.type">
        <CircleAlert v-if="store.toast.type === 'error'" :size="16" color="#fca5a5" />
        <CheckCircle2 v-else :size="16" color="#6ee7b7" />
        {{ store.toast.message }}
      </div>
    </transition>
  </div>
</template>

<style scoped>
.fade-enter-active, .fade-leave-active { transition: opacity .2s ease; }
.fade-enter-from, .fade-leave-to { opacity: 0; }
.auth-view { min-height: 100vh; }
.user-block { display: flex; align-items: center; gap: 9px; padding-left: 4px; }
.user-meta { display: grid; line-height: 1.3; }
.user-meta b { font-size: 12px; color: var(--navy-800); }
.user-meta small { font-size: 10px; color: var(--muted); }
.toast.error { background: #7f1d1d; }
@media (max-width: 1180px) { .user-meta { display: none; } }
</style>
