<script setup>
import { ref, computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Bot, LockKeyhole, UserRound, ArrowRight, ShieldCheck,
  Sparkles, Database, Activity, KeyRound,
} from 'lucide-vue-next'
import { store } from '../store'
import { USE_MOCK } from '../api/index.js'
import { ACCOUNTS, LIVE_ACCOUNTS, DEFAULT_PASSWORD } from '../data/auth'

const router = useRouter()
const route = useRoute()

const username = ref('')
const password = ref('')
const loading = ref(false)
const error = ref(null)
const accounts = USE_MOCK ? ACCOUNTS : LIVE_ACCOUNTS

const features = [
  { icon: Sparkles, title: '5 类智能 Agent', desc: '客服 · 投顾 · 风控 · 数据分析 · 业务操作' },
  { icon: Database, title: '4 项核心技术', desc: 'RAG · GraphRAG · NL2SQL · NL2API' },
  { icon: ShieldCheck, title: '合规红线内置', desc: '适当性校验 · RBAC · 二次确认 · 留痕' },
  { icon: Activity, title: '三层记忆体系', desc: '短期会话 · 中期画像 · 长期知识图谱' },
]

// 快捷登录按角色分组：真实账号只有 title，Mock 账号有 role 字段；统一归纳成组名。
// 匹配顺序固定：客户经理先于客户（客户经理头衔含「客户」二字），未知角色进「其他」。
const ROLE_GROUP_ORDER = ['客户', '理财顾问', '客户经理', '风控', '内部员工', '管理员']
function groupOf(a) {
  const text = `${a.role || ''} ${a.title || ''}`
  if (/客户经理/.test(text)) return '客户经理'
  if (/理财顾问/.test(text) || a.role === 'advisor') return '理财顾问'
  if (/风控/.test(text) || a.role === 'risk') return '风控'
  if (/内部员工|经营分析/.test(text) || a.role === 'analyst') return '内部员工'
  if (/管理员/.test(text) || a.role === 'admin') return '管理员'
  if (/客户/.test(text) || a.role === 'customer') return '客户'
  return '其他'
}
const accountGroups = computed(() => {
  const groups = new Map()
  for (const a of accounts) {
    const g = groupOf(a)
    if (!groups.has(g)) groups.set(g, [])
    groups.get(g).push(a)
  }
  const ordered = ROLE_GROUP_ORDER.filter((g) => groups.has(g)).map((g) => ({ label: g, items: groups.get(g) }))
  if (groups.has('其他')) ordered.push({ label: '其他', items: groups.get('其他') })
  return ordered
})

function quickLogin(account) {
  if (loading.value) return
  username.value = account.username
  password.value = DEFAULT_PASSWORD
  error.value = null
  submit()
}

async function submit() {
  if (loading.value) return
  if (!username.value.trim() || !password.value) {
    error.value = { code: 400, message: '请输入用户名和密码' }
    return
  }
  loading.value = true
  error.value = null
  const res = await store.login(username.value, password.value)
  loading.value = false
  if (!res.ok) {
    error.value = store.lastError
    return
  }
  const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/dashboard'
  router.push(redirect)
}
</script>

<template>
  <el-row class="login-shell" :gutter="0">
    <el-col :xs="0" :sm="0" :md="12" class="login-brand">
      <div class="brand-top">
        <div class="brand-mark"><Bot :size="24" /></div>
        <div>
          <div class="brand-name">智能财富管家</div>
          <div class="brand-sub">WEALTH STEWARD · AGENT PLATFORM</div>
        </div>
      </div>

      <div class="brand-middle brand-glass">
        <div class="eyebrow">XX科技 · 智能财富管理平台</div>
        <h1>让每一次财富决策<br />都有据可依</h1>
        <p>统一入口串联五大智能体，以合规为边界，以数据为底座，构建可解释、可追溯的财富服务体验。</p>
        <el-row :gutter="20" style="row-gap:14px">
          <el-col v-for="f in features" :key="f.title" :span="12"><div class="feature">
            <div class="feature-icon"><component :is="f.icon" :size="17" /></div>
            <div>
              <div class="feature-title">{{ f.title }}</div>
              <div class="feature-desc">{{ f.desc }}</div>
            </div>
          </div></el-col>
        </el-row>
      </div>

      <div class="brand-bottom">
        <el-tag :type="USE_MOCK ? 'warning' : 'success'" effect="dark" size="small" class="login-env-tag">
          <el-badge is-dot type="success" class="status-dot"><span class="status-dot-anchor"></span></el-badge>
          {{ USE_MOCK ? 'Mock 环境 · 所有数据均为演示样例' : '已连接后端 · 请使用已分配的账号登录' }}
        </el-tag>
        <span>v1.0 · 2026</span>
      </div>
    </el-col>

    <el-col :xs="24" :md="12" class="login-panel">
      <div class="login-box glass-strong">
        <div class="login-heading">
          <div class="login-icon"><KeyRound :size="22" /></div>
          <h2>登录工作台</h2>
          <p>{{ USE_MOCK ? '使用演示账号进入系统，登录后身份决定可见页面与可执行操作' : '使用真实账号登录，切换角色请退出后重新登录' }}</p>
        </div>

        <el-form class="login-form" label-position="top" size="large" @submit.prevent="submit">
          <el-form-item label="用户名">
            <el-input v-model="username" autocomplete="username" placeholder="请输入用户名">
              <template #prefix><UserRound :size="15" /></template>
            </el-input>
          </el-form-item>

          <el-form-item label="密码">
            <el-input
              v-model="password"
              type="password"
              show-password
              autocomplete="current-password"
              placeholder="请输入密码"
              @keyup.enter="submit"
            >
              <template #prefix><LockKeyhole :size="15" /></template>
            </el-input>
          </el-form-item>

          <el-alert
            v-if="error"
            type="error"
            :title="error.message"
            :description="error.trace_id ? `trace_id: ${error.trace_id}` : undefined"
            :closable="false"
            show-icon
          />

          <el-button
            class="login-submit"
            type="primary"
            native-type="submit"
            size="large"
            :loading="loading"
          >
            <span>{{ loading ? '正在验证…' : '登录' }}</span>
            <ArrowRight v-if="!loading" :size="16" />
          </el-button>
        </el-form>

        <el-divider class="login-divider">{{ USE_MOCK ? "演示账号快速登录" : "测试账号快速登录" }}</el-divider>

        <div v-for="g in accountGroups" :key="g.label" class="account-group">
          <div class="account-group-label">{{ g.label }}</div>
          <el-row :gutter="8" style="row-gap:8px">
            <el-col v-for="a in g.items" :key="a.username" :span="g.items.length === 1 ? 24 : 12"><el-button class="account-chip" :type="username === a.username ? 'primary' : undefined" plain :class="{ active: username === a.username }" :disabled="loading" :title="a.title" @click="quickLogin(a)">
              <el-avatar :size="28" shape="square" class="chip-avatar">{{ a.initials }}</el-avatar>
              <span class="chip-text">
                <b>{{ a.name }}<el-tag size="small" effect="plain" class="chip-role-tag">{{ g.label }}</el-tag></b>
                <small>{{ a.username }}</small>
              </span>
            </el-button></el-col>
          </el-row>
        </div>

        <el-alert class="login-tip" type="info" :closable="false" show-icon>
          <template #title>
            <span v-if="USE_MOCK">初始密码统一为 <b>{{ DEFAULT_PASSWORD }}</b>；采用 Mock JWT（HS256 · 24h），无 Token 返回 401，越权返回 403。</span>
            <span v-else>点击账号直接登录，测试账号初始密码统一为 <b>{{ DEFAULT_PASSWORD }}</b>；权限由服务端校验。</span>
          </template>
        </el-alert>
      </div>

      <div class="login-footer">XX科技 · 教学演示系统 · {{ USE_MOCK ? '不涉及真实资金与真实认证' : '不涉及真实资金' }}</div>
    </el-col>
  </el-row>
</template>

<style scoped>
.login-shell { min-height: 100vh; row-gap: 0; }
.login-brand {
  position: relative; overflow: hidden; padding: 38px 52px; display: flex; flex-direction: column;
  background: radial-gradient(circle at 78% 18%, rgba(201,168,76,.18), transparent 42%),
              linear-gradient(160deg, #0b1730 0%, #122444 58%, #1c355d 100%);
  color: #fff;
}
.login-brand::after {
  content: ''; position: absolute; right: -180px; bottom: -220px; width: 560px; height: 560px;
  border: 1px solid rgba(201,168,76,.14); border-radius: 50%; box-shadow: 0 0 0 60px rgba(201,168,76,.035), 0 0 0 140px rgba(201,168,76,.02);
}
.brand-top { display: flex; align-items: center; gap: 13px; position: relative; z-index: 1; }
.brand-mark { width: 44px; height: 44px; border-radius: 12px; display: grid; place-items: center; background: linear-gradient(135deg, var(--gold-400), var(--gold-500)); color: var(--navy-900); }
.brand-name { font-size: 17px; font-weight: 700; letter-spacing: .4px; }
.brand-sub { font-size: 10px; color: rgba(255,255,255,.42); letter-spacing: 1.4px; margin-top: 3px; }
/* 品牌区玻璃面板：深色半透明叠在品牌底图上，文字区仍保持高对比实色 */
.brand-glass {
  background: rgba(11, 23, 48, 0.42);
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 18px;
  padding: 26px 28px;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.24);
}
@supports (backdrop-filter: blur(1px)) {
  .brand-glass { backdrop-filter: blur(10px) saturate(1.2); -webkit-backdrop-filter: blur(10px) saturate(1.2); }
}
html.reduce-transparency .brand-glass {
  background: rgba(11, 23, 48, 0.92);
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
}
.brand-middle { position: relative; z-index: 1; margin: auto 0; max-width: 560px; }
.eyebrow { font-size: 11px; letter-spacing: 2px; color: var(--gold-400); margin-bottom: 18px; }
.brand-middle h1 { font-size: clamp(30px, 3.3vw, 46px); line-height: 1.28; margin: 0 0 18px; font-weight: 700; letter-spacing: -.5px; }
.brand-middle > p { font-size: 13.5px; line-height: 1.9; color: rgba(255,255,255,.78); max-width: 460px; margin: 0 0 34px; }
.feature { display: flex; gap: 11px; align-items: flex-start; }
.feature-icon { width: 32px; height: 32px; flex: 0 0 32px; border-radius: 9px; display: grid; place-items: center; background: rgba(201,168,76,.16); color: var(--gold-400); }
.feature-title { font-size: 12.5px; font-weight: 600; }
.feature-desc { font-size: 10.5px; color: rgba(255,255,255,.6); margin-top: 4px; line-height: 1.5; }
.brand-bottom { position: relative; z-index: 1; display: flex; justify-content: space-between; align-items: center; font-size: 11px; color: rgba(255,255,255,.4); margin-top: 24px; }

.login-panel { min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 40px 32px 22px; }
/* 登录卡片：浮层级玻璃（.glass-strong 工具类），内部输入框实底 */
.login-box { width: min(430px, 100%); border-radius: 18px; padding: 28px 28px 24px; }
.login-heading { margin-bottom: 22px; }
.login-icon { width: 46px; height: 46px; border-radius: 13px; background: var(--navy-800); color: var(--gold-400); display: grid; place-items: center; margin-bottom: 17px; }
.login-heading h2 { font-size: 24px; margin: 0 0 7px; color: var(--navy-900); }
.login-heading p { font-size: 12px; color: var(--text-secondary); margin: 0; line-height: 1.7; }
.login-form { display: flex; flex-direction: column; gap: 2px; }
.login-form :deep(.el-form-item) { margin-bottom: 16px; }
.login-submit { width: 100%; height: 44px; font-weight: 700; font-size: 13.5px; letter-spacing: .5px; margin-top: 2px; display: flex; gap: 8px; }
.login-submit :deep(span) { display: inline-flex; align-items: center; gap: 8px; }
.login-divider { margin: 24px 0 14px; --el-border-color: var(--border); font-size: 11px; }
/* 按角色分组的快捷登录卡片：组名小标题 + 卡片显示姓名、用户名、角色标签 */
.account-group { margin-bottom: 12px; }
.account-group-label { font-size: 11px; font-weight: 600; color: var(--text-secondary); margin: 0 0 7px 2px; letter-spacing: .6px; }
.account-chip.el-button { width: 100%; height: auto; margin: 0; padding: 9px 10px; background: rgba(255,255,255,.8); }
.account-chip :deep(> span) { width: 100%; display: flex; gap: 9px; align-items: center; text-align: left; }
.account-chip:hover, .account-chip.active { border-color: var(--gold-500); background: #fffcf3; }
.chip-avatar { flex: 0 0 28px; border-radius: 8px; background: var(--navy-800); color: var(--gold-400); font-size: 12px; font-weight: 700; }
.login-env-tag { border: none; background: rgba(255,255,255,.1); color: rgba(255,255,255,.75); }
.chip-text { min-width: 0; display: grid; }
.chip-text b { font-size: 11.5px; color: var(--navy-800); display: flex; align-items: center; gap: 6px; }
.chip-role-tag { font-size: 10px; height: 17px; padding: 0 5px; --el-tag-bg-color: var(--gold-100); --el-tag-border-color: rgba(201,168,76,.4); --el-tag-text-color: #8a6b1f; }
.chip-text small { font-size: 10px; color: var(--muted); margin-top: 2px; font-family: Consolas, monospace; }
.login-tip { margin-top: 14px; --el-alert-bg-color: var(--blue-soft); font-size: 11px; }
.login-tip :deep(.el-alert__title) { font-size: 11.5px; line-height: 1.7; }
.login-footer { margin-top: 20px; font-size: 10.5px; color: var(--text-secondary); }

@media (max-width: 991px) {
  .login-brand { display: none; }
  .login-panel { min-height: 100vh; }
}
</style>
