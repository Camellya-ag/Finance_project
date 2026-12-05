<script setup>
import { computed, watch, ref, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import zhCn from 'element-plus/dist/locale/zh-cn.mjs'
import {
  LayoutDashboard, Headset, Sparkles, ShieldAlert, Database,
  ArrowLeftRight, UsersRound, ChevronsLeft, ChevronsRight, Bell,
  ChevronRight, Bot, ClipboardList, BookOpen, Network,
  LogOut, ClipboardCheck,
} from 'lucide-vue-next'
import { store, ROLES } from './store'
import { USE_MOCK } from './api/index.js'

const route = useRoute()
const router = useRouter()
const compactViewport = ref(window.matchMedia('(max-width: 900px)').matches)
const compactCollapsed = ref(true)
const menuCollapsed = computed({
  get: () => compactViewport.value ? compactCollapsed.value : store.navCollapsed,
  set: (value) => {
    if (compactViewport.value) compactCollapsed.value = value
    else store.navCollapsed = value
  },
})
const viewportQuery = window.matchMedia('(max-width: 900px)')
function updateViewport() { compactViewport.value = viewportQuery.matches }
onMounted(() => { updateViewport(); viewportQuery.addEventListener('change', updateViewport) })
onUnmounted(() => viewportQuery.removeEventListener('change', updateViewport))

// 统一提示：store.notify 仍只改状态，这里用 ElMessage 呈现（错误 4.5s，成功 3s）
watch(() => store.toast, (toast) => {
  if (!toast) return
  ElMessage({
    message: toast.message,
    type: toast.type === 'error' ? 'error' : 'success',
    duration: toast.type === 'error' ? 4500 : 3000,
    grouping: true,
  })
})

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
  <el-config-provider :locale="zhCn">
  <div v-if="!store.isLoggedIn" class="auth-view"><router-view /></div>

  <el-container v-else class="wealth-shell">
    <el-aside class="wealth-sidebar" :width="menuCollapsed ? '72px' : '248px'">
      <div class="brand">
        <div class="brand-mark"><Bot :size="20" /></div>
        <div v-if="!menuCollapsed">
          <div class="brand-name">智能财富管家</div>
          <div class="brand-sub">WEALTH STEWARD · DEMO</div>
        </div>
      </div>

      <el-menu
        router
        :default-active="route.path"
        :collapse="menuCollapsed"
        :collapse-transition="false"
        background-color="transparent"
        text-color="#b9c3d3"
        active-text-color="#dcc071"
      >
        <el-menu-item-group v-for="group in visibleGroups" :key="group.label" :title="menuCollapsed ? '' : group.label">
          <el-menu-item v-for="item in group.items" :key="item.path" :index="item.path" :title="item.label">
            <el-icon><component :is="item.icon" :size="17" /></el-icon>
            <template #title>
              <span style="flex:1">{{ item.label }}</span>
              <el-badge v-if="item.badge" :value="item.badge" />
            </template>
          </el-menu-item>
        </el-menu-item-group>
      </el-menu>

      <div class="sidebar-footer">
        <div class="env-badge">
          <span class="dot"></span>
          <span v-if="!menuCollapsed">{{ USE_MOCK ? 'Mock 环境 · v1.0 原型' : '已连接后端' }}</span>
        </div>
      </div>
    </el-aside>

    <el-container direction="vertical" class="wealth-content">
      <el-header height="64px" class="wealth-header">
        <div class="breadcrumb">
          <span>{{ currentGroup }}</span>
          <ChevronRight :size="13" />
          <strong>{{ currentTitle }}</strong>
        </div>
        <div class="topbar-right">
          <el-button circle title="收起/展开导航" aria-label="收起或展开导航" @click="menuCollapsed = !menuCollapsed">
            <ChevronsLeft v-if="!menuCollapsed" :size="15" />
            <ChevronsRight v-else :size="15" />
          </el-button>
          <div v-if="store.demoSwitch" class="role-switch" title="仅演示：默认关闭，配置 VITE_DEMO_SWITCH=true 才显示">
            <label>仅演示身份</label>
            <el-select
              :model-value="store.role"
              size="small"
              style="width: 168px"
              aria-label="仅演示身份切换"
              @change="store.switchRole"
            >
              <el-option v-for="r in ROLES" :key="r.key" :value="r.key" :label="`${r.label} · ${r.user}`" />
            </el-select>
          </div>
          <el-badge v-if="USE_MOCK" is-dot>
            <el-button circle title="通知" aria-label="通知" @click="store.notify('当前有 3 条待处理预警')"><Bell :size="15" /></el-button>
          </el-badge>
          <div class="user-block">
            <div class="avatar" :title="store.user?.name">{{ store.currentRole.initials }}</div>
            <div class="user-meta">
              <b>{{ store.user?.name }}</b>
              <small>{{ store.currentRole.tag }}</small>
            </div>
          </div>
          <el-button circle title="退出登录" aria-label="退出登录" @click="logout"><LogOut :size="15" /></el-button>
        </div>
      </el-header>

      <el-main class="page-content">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
  </el-config-provider>
</template>

<style scoped>
.auth-view { min-height: 100vh; }
.user-block { display: flex; align-items: center; gap: 9px; padding-left: 4px; }
.user-meta { display: grid; line-height: 1.3; }
.user-meta b { font-size: 12px; color: var(--navy-800); }
.user-meta small { font-size: 10px; color: var(--muted); }
@media (max-width: 1180px) { .user-meta { display: none; } }
</style>
