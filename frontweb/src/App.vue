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
import { USE_MOCK, api } from './api/index.js'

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

// 「减弱透明」开关：给 html 加 class 切换全站玻璃为实底，状态持久化到 localStorage；
// 只改 CSS 变量与 class，不重建组件树，切换不丢失对话记录和滚动位置。
const REDUCE_KEY = 'jr_reduce_transparency'
const reduceTransparency = ref(localStorage.getItem(REDUCE_KEY) === '1')
watch(reduceTransparency, (on) => {
  document.documentElement.classList.toggle('reduce-transparency', on)
  localStorage.setItem(REDUCE_KEY, on ? '1' : '0')
}, { immediate: true })

// 顶栏玻璃滚动加深：只切换 class（背景与投影变化），内容位置不动。
const headerScrolled = ref(false)
function onShellScroll() { headerScrolled.value = window.scrollY > 8 }
onMounted(() => { onShellScroll(); window.addEventListener('scroll', onShellScroll, { passive: true }) })
onUnmounted(() => window.removeEventListener('scroll', onShellScroll))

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

// ---------- 通知铃铛（API 2.12，FR-803）：员工每 15 秒增量轮询本人通知；客户不显示 ----------
const NOTIF_POLL_MS = 15000
const notifications = ref([])
const unreadCount = ref(0)
const notifOpen = ref(false)
let sinceTime = ''
let pollTimer = null
// 风控类通知（risk_alert / suspicious_intent）的 ref_id 是预警 ID，仅风控专员与管理员可跳转打开
const canOpenAlert = computed(() => ['risk', 'admin'].includes(store.role))
const showBell = computed(() => !USE_MOCK && store.isLoggedIn && store.isStaff)

function fmtNotifTime(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

async function pollNotifications() {
  if (!store.isLoggedIn || !store.isStaff) return
  const res = await api.notificationsSince(sinceTime)
  if (res.code !== 200 || !Array.isArray(res.data)) return  // 失败静默：下一轮再试，不打断使用
  if (!res.data.length) return
  // 返回按时间升序/乱序都有可能：统一按时间排序后截取，since 取最大一条
  const items = [...res.data].sort((a, b) => String(a.create_time).localeCompare(String(b.create_time)))
  // 去重（类型 + 引用 + 时间）：同秒写入的通知在下一轮增量里会重复出现，按服务端字段识别为同一条
  const notifKey = (n) => `${n.type}|${n.ref_id}|${n.create_time}`
  const seen = new Set(notifications.value.map(notifKey))
  const fresh = items.filter((n) => !seen.has(notifKey(n)))
  if (!sinceTime) {
    // 首轮全量回填：作为最近通知列表展示，不计未读
    notifications.value = items.filter((n, i) => items.findIndex((m) => notifKey(m) === notifKey(n)) === i).slice(-50)
  } else {
    if (!fresh.length) {
      sinceTime = items[items.length - 1].create_time || sinceTime
      return
    }
    notifications.value = [...notifications.value, ...fresh].slice(-50)
    unreadCount.value += fresh.length
    const latest = fresh[fresh.length - 1]
    store.notify(`${latest.title}：${latest.customer || '—'}`)
  }
  sinceTime = items[items.length - 1].create_time || sinceTime
}

function startPolling() {
  if (pollTimer) return
  notifications.value = []
  unreadCount.value = 0
  sinceTime = ''
  pollNotifications()
  pollTimer = setInterval(pollNotifications, NOTIF_POLL_MS)
}
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
  sinceTime = ''
  unreadCount.value = 0
  notifications.value = []
}

watch(showBell, (on) => { on ? startPolling() : stopPolling() }, { immediate: true })
onUnmounted(stopPolling)

function openNotifPanel() {
  unreadCount.value = 0
}

function clickNotification(n) {
  unreadCount.value = 0
  if (['risk_alert', 'suspicious_intent'].includes(n.type) && canOpenAlert.value && n.ref_id) {
    notifOpen.value = false
    router.push({ path: '/risk', query: { alert: n.ref_id } })
  }
}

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
        <el-tag :type="USE_MOCK ? 'warning' : 'success'" effect="dark" size="small" class="env-tag">
          <el-badge is-dot type="success" class="env-dot"><span class="env-dot-anchor"></span></el-badge>
          <span v-if="!menuCollapsed">{{ USE_MOCK ? 'Mock 环境 · v1.0 原型' : '已连接后端' }}</span>
        </el-tag>
      </div>
    </el-aside>

    <el-container direction="vertical" class="wealth-content">
      <el-header height="64px" class="wealth-header" :class="{ 'is-scrolled': headerScrolled }">
        <el-breadcrumb :separator-icon="ChevronRight" class="wealth-breadcrumb">
          <el-breadcrumb-item>{{ currentGroup }}</el-breadcrumb-item>
          <el-breadcrumb-item><b class="crumb-current">{{ currentTitle }}</b></el-breadcrumb-item>
        </el-breadcrumb>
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
          <!-- 真实模式：员工通知铃铛，15 秒轮询本人通知；点开清零未读 -->
          <el-popover v-if="showBell" v-model:visible="notifOpen" placement="bottom-end" :width="360" trigger="click" @show="openNotifPanel">
            <template #reference>
              <el-badge :value="unreadCount" :hidden="!unreadCount" :max="99">
                <el-button circle title="通知" aria-label="通知"><Bell :size="15" /></el-button>
              </el-badge>
            </template>
            <div class="notif-panel">
              <div class="row between" style="margin-bottom:8px">
                <b class="small">通知 · 最近 {{ notifications.length }} 条</b>
                <span class="tiny muted">每 15 秒轮询</span>
              </div>
              <el-empty v-if="!notifications.length" :image-size="48" description="暂无通知" />
              <div
                v-for="(n, i) in [...notifications].reverse()"
                :key="i"
                class="notif-item"
                :class="{ clickable: ['risk_alert', 'suspicious_intent'].includes(n.type) && canOpenAlert && n.ref_id }"
                @click="clickNotification(n)"
              >
                <div class="row between">
                  <el-tag size="small" :type="n.type === 'risk_alert' ? 'danger' : n.type === 'suspicious_intent' ? 'warning' : 'info'" effect="plain">{{ n.title }}</el-tag>
                  <span class="tiny muted">{{ fmtNotifTime(n.create_time) }}</span>
                </div>
                <div class="tiny mt-8" style="margin-top:5px">
                  客户 {{ n.customer || '—' }}
                  <template v-if="['risk_alert', 'suspicious_intent'].includes(n.type)">
                    · 预警 #{{ n.ref_id }}<span v-if="canOpenAlert" class="muted">（点击打开）</span>
                  </template>
                  <template v-else-if="n.type === 'work_order_change'">· 工单 #{{ n.ref_id }}</template>
                </div>
              </div>
            </div>
          </el-popover>
          <div class="reduce-switch" title="开启后全站玻璃效果改为实底，刷新后保持">
            <label for="reduce-transparency-switch">减弱透明</label>
            <el-switch
              id="reduce-transparency-switch"
              v-model="reduceTransparency"
              size="small"
              aria-label="减弱透明"
            />
          </div>
          <div class="user-block">
            <el-avatar :size="34" class="user-avatar" :title="store.user?.name">{{ store.currentRole.initials }}</el-avatar>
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
.user-avatar { background: var(--navy-700); color: var(--gold-400); font-weight: 700; font-size: 13px; flex: 0 0 34px; }
.user-meta { display: grid; line-height: 1.3; }
.user-meta b { font-size: 12px; color: var(--navy-800); }
.user-meta small { font-size: 10px; color: var(--muted); }
.env-tag { border: none; background: rgba(255,255,255,.08); color: rgba(255,255,255,.72); display: inline-flex; align-items: center; gap: 2px; }
.env-dot :deep(.el-badge__content) { position: static; transform: none; border: none; box-shadow: 0 0 0 3px rgba(52,211,153,.18); }
.env-dot-anchor { display: inline-block; width: 0; height: 10px; }
.notif-panel { max-height: 420px; overflow-y: auto; }
.notif-item { padding: 8px 6px; border-bottom: 1px dashed var(--border); border-radius: 6px; }
.notif-item.clickable { cursor: pointer; }
.notif-item.clickable:hover { background: var(--glass-content-bg); }
.crumb-current { color: var(--navy-800); font-weight: 600; font-size: 14px; }
.wealth-breadcrumb { font-size: 12.5px; }
@media (max-width: 1180px) { .user-meta { display: none; } }
</style>
