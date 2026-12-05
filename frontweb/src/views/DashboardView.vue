<script setup>
import { computed, ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import {
  TrendingUp, UsersRound, ShieldAlert, PackageOpen, ArrowUpRight,
  Headset, Sparkles, Database, ArrowLeftRight, Play, Radio,
  ChevronRight, CircleDot, Clock3, Bot,
} from 'lucide-vue-next'
import { store } from '../store'
import api from '../api/index.js'
// demoScenarios 为演示脚本验收测试集；预警、产品、事件均改由 API 异步加载。
import { demoScenarios } from '../api/fixtures.js'

const router = useRouter()

const alerts = ref([])
const productList = ref([])
const notifications = ref([])
const apiError = ref(null)

const CODE_TEXT = {
  400: '参数错误或状态流转非法',
  401: '登录状态已失效',
  403: '您无权执行该操作',
  404: '资源不存在',
  500: '服务异常，请稍后重试',
  1001: '模型调用失败，已按降级策略返回兜底结果',
  1002: '检索无结果，请调整问题后重试',
  1003: '查询执行失败，请检查查询条件',
  1004: '触发风控规则，已进入核查流程',
  1005: '适当性不匹配，当前操作已被拦截',
}

// 统一响应检查：非 200 显示 message + trace_id；网络异常单独提示；401 由 API 层统一处理，这里不跳页。
function fail(res) {
  if (res && res.code === 200) return false
  const code = res?.code ?? 500
  const network = Boolean(res?.network_error)
  const message = res?.message || CODE_TEXT[code] || '请求失败'
  const trace_id = res?.trace_id || ''
  apiError.value = { code, message, trace_id, network }
  const suffix = trace_id ? ` · trace_id: ${trace_id}` : ''
  store.notify(network ? `网络异常，请稍后重试${suffix}` : `【${code}】${message}${suffix}`, 'error')
  return true
}

// 通知接口返回 { type, detail, create_time }，这里只做与事件面板同构的展示映射。
const EVENT_COLOR = {
  suspicious_intent: 'purple', risk_alert: 'red', large_transaction: 'orange',
  profile_update: 'blue', work_order_change: 'green', knowledge_update: 'blue',
}
function mapNotifications(items) {
  return (items || []).map((n) => ({
    event: n.type || n.title || 'event',
    time: n.create_time ? String(n.create_time).slice(11, 19) : (n.time || ''),
    detail: n.detail || '',
    color: EVENT_COLOR[n.type] || 'blue',
  }))
}

onMounted(async () => {
  const [alertRes, productRes, noticeRes] = await Promise.all([
    api.riskAlerts({ page: 1, page_size: 100 }),
    api.products({ page: 1, page_size: 100 }),
    api.notifications(),
  ])
  if (!fail(alertRes)) alerts.value = alertRes.data?.items || []
  if (!fail(productRes)) productList.value = productRes.data?.items || []
  if (!fail(noticeRes)) notifications.value = mapNotifications(noticeRes.data?.items || [])
})

const routeName = (path) => String(path).replace(/^\//, '')
const stepAllowed = (step) => store.can(routeName(step.route))
const scenarioAllowed = (s) => store.can(routeName(s.target))

function goStep(step) {
  if (!stepAllowed(step)) {
    store.notify(`当前身份无权限访问 ${step.route}（403）`, 'error')
    return
  }
  router.push(step.route)
}

const expandedId = ref('')

const activeAlerts = computed(() => alerts.value.filter((a) => a.status === 'pending' || a.status === 'processing'))
const levelMix = computed(() => ['红', '黄', '蓝'].map((k) => {
  const key = { 红: 'red', 黄: 'yellow', 蓝: 'blue' }[k]
  return `${k}色 ${alerts.value.filter((a) => a.level === key).length}`
}).join(' · '))
const productRisks = computed(() => [...new Set(productList.value.map((p) => p.risk))].sort())

const stats = computed(() => [
  { label: '服务客户数', value: '1,860', unit: '人', change: '+12.4%', icon: UsersRound, color: '#2f6bff', soft: '#eaf1ff', note: '较上月' },
  { label: '管理资产 AUM', value: '13.48', unit: '亿元', change: '+5.8%', icon: TrendingUp, color: '#c9a84c', soft: '#f7f0dc', note: '较上月' },
  { label: '待核查线索', value: String(activeAlerts.value.length), unit: '条', change: levelMix.value, icon: ShieldAlert, color: '#dc2626', soft: '#fdecec', note: '未处理 / 处理中' },
  { label: '在售理财产品', value: String(productList.value.length), unit: '只', change: `覆盖 ${productRisks.value.join('–')}`, icon: PackageOpen, color: '#16a34a', soft: '#e9f8ef', note: '知识库已同步' },
])

const agents = [
  { name: '智能客服 Agent', desc: '知识问答 · 来源引用 · 转人工', icon: Headset, path: '/customer-service', color: '#2f6bff', tech: 'RAG' },
  { name: '投顾助手 Agent', desc: '画像研判 · 适当性过滤 · 推荐', icon: Sparkles, path: '/advisor', color: '#16a34a', tech: 'GraphRAG' },
  { name: '风控监测 Agent', desc: '20 条规则 · 三级预警 · 工单', icon: ShieldAlert, path: '/risk', color: '#dc2626', tech: 'Rule Engine' },
  { name: '数据分析 Agent', desc: '自然语言查数 · SQL + 解读', icon: Database, path: '/analyst', color: '#7c3aed', tech: 'NL2SQL' },
  { name: '业务操作 Agent', desc: '申购 / 赎回 / 转账 · 二次确认', icon: ArrowLeftRight, path: '/operator', color: '#e08a0b', tech: 'NL2API' },
]
const visibleAgents = computed(() => agents.filter((a) => store.can(routeName(a.path))))
const entryPath = computed(() => store.can('customer-service') ? '/customer-service' : store.can('advisor') ? '/advisor' : '/dashboard')

// el-tag 类型映射：红 → danger，黄 → warning，蓝 → primary
const levelTag = { red: 'danger', yellow: 'warning', blue: 'primary' }
const levelText = { red: '红色', yellow: '黄色', blue: '蓝色' }
const pending = computed(() => alerts.value.slice(0, 5))
const eventTypes = computed(() => [...new Set(notifications.value.map((e) => e.event))])
const eventCount = (type) => notifications.value.filter((e) => e.event === type).length
const greeting = computed(() => {
  const h = new Date().getHours()
  return h < 11 ? '早上好' : h < 14 ? '中午好' : h < 18 ? '下午好' : '晚上好'
})
</script>

<template>
  <div>
    <el-alert v-if="apiError" type="error" :closable="false" show-icon class="mb-16" style="font-size:12px">
      <span>【{{ apiError.code }}】{{ apiError.message }}<template v-if="apiError.trace_id"> · trace_id: {{ apiError.trace_id }}</template></span>
    </el-alert>

    <div class="page-heading">
      <div>
        <h1 class="page-title">{{ greeting }}，{{ store.currentRole.user }}</h1>
        <p class="page-desc">智能财富管家系统 · 统一演示工作台 · 数据经 API 层统一获取</p>
      </div>
      <div class="page-actions">
        <el-tag size="small" type="warning" effect="plain"><CircleDot :size="12" style="margin-right:3px" /> 统一执行骨架运行中</el-tag>
        <el-button type="primary" @click="router.push(entryPath)"><Bot :size="15" style="margin-right:3px" /> 进入统一对话入口</el-button>
      </div>
    </div>

    <el-row class="mb-16" :gutter="16" style="row-gap:16px">
      <el-col v-for="s in stats" :key="s.label" :xs="24" :md="6">
        <el-card>
          <div class="between">
            <span class="small muted">{{ s.label }}</span>
            <span :style="{ background: s.soft, color: s.color, width: 32, height: 32, borderRadius: 9, display: 'grid', placeItems: 'center' }">
              <component :is="s.icon" :size="17" />
            </span>
          </div>
          <div class="row" style="align-items:baseline;gap:5px;margin-top:12px">
            <span style="font-size:27px;font-weight:700;color:var(--navy-900);letter-spacing:-.5px">{{ s.value }}</span>
            <span class="small muted">{{ s.unit }}</span>
          </div>
          <div class="row small mt-8" style="color:var(--green);font-weight:600">
            <ArrowUpRight :size="13" /> {{ s.change }} <span class="muted" style="font-weight:400">{{ s.note }}</span>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-row class="mb-16" :gutter="16" style="row-gap:16px">
      <el-col :xs="24" :md="14">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between">
              <div><h2 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)">{{ visibleAgents.length }} 个 Agent 工作台</h2><div class="tiny muted mt-8">仅展示当前身份可访问的 Agent</div></div>
              <el-tag size="small" type="info" effect="plain">统一骨架 + 5 套策略</el-tag>
            </div>
          </template>
          <el-row :gutter="16" style="row-gap:16px;padding:16px 18px 18px">
            <el-col v-for="a in visibleAgents" :key="a.name" :xs="24" :md="8"><el-link :href="'#' + a.path" underline="never" class="agent-link"><el-card shadow="hover" :body-style="{ padding: '14px' }" style="width:100%">
                <div class="agent-icon" :style="{ background: a.color + '16', color: a.color }"><component :is="a.icon" :size="20" /></div>
                <div class="strong" style="font-size:13px;color:var(--navy-800)">{{ a.name }}</div>
                <div class="tiny muted" style="line-height:1.6;margin-top:5px">{{ a.desc }}</div>
                <div class="row between" style="margin-top:14px">
                  <el-tag size="small" type="info" effect="plain" style="font-size:10px">{{ a.tech }}</el-tag>
                  <ChevronRight :size="14" color="#94a3b8" />
                </div>
              </el-card></el-link></el-col>
          </el-row>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="10">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between">
              <div><h2 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)">演示脚本 · 5 个场景</h2><div class="tiny muted mt-8">点击场景展开步骤，逐步点通全流程</div></div>
              <Play :size="16" color="#c9a84c" />
            </div>
          </template>
          <div style="padding:8px 14px 14px">
            <el-collapse v-model="expandedId" accordion>
              <el-collapse-item v-for="s in demoScenarios" :key="s.id" :name="s.id">
                <template #title>
                  <div class="row" style="flex:1;gap:10px;padding-right:8px">
                    <span class="scenario-num" :class="'c-' + s.color">{{ String(s.id).padStart(2, '0') }}</span>
                    <span style="flex:1;text-align:left;line-height:1.6">
                      <span class="strong" style="display:block;font-size:12.5px;color:var(--navy-800)">{{ s.title }}</span>
                      <span class="tiny muted">{{ s.desc }}</span>
                    </span>
                    <el-tag size="small" :type="scenarioAllowed(s) ? 'success' : 'danger'" style="font-size:10px">{{ scenarioAllowed(s) ? '有权限' : '无权限' }}</el-tag>
                  </div>
                </template>
                <div class="steps">
                  <div v-for="(step, i) in s.steps" :key="step.route + i" class="step">
                    <el-button style="width:100%;height:auto" :type="stepAllowed(step) ? 'primary' : 'default'" plain @click="goStep(step)">
                      <span class="row" style="width:100%;gap:8px;white-space:normal">
                        <span class="step-no">{{ i + 1 }}</span>
                        <span class="step-label">{{ step.label }}</span>
                        <el-tag size="small" :type="stepAllowed(step) ? 'success' : 'danger'" style="font-size:9px">{{ stepAllowed(step) ? '可进入' : '无权限 403' }}</el-tag>
                        <ChevronRight :size="12" color="#94a3b8" />
                      </span>
                    </el-button>
                  </div>
                  <div class="tiny muted" style="padding:2px 8px 6px">按步骤依次点击即可从头到尾演练；无权限步骤会给出 403 提示且不跳转。</div>
                </div>
              </el-collapse-item>
            </el-collapse>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-row v-if="store.isStaff" :gutter="16" style="row-gap:16px">
      <el-col :xs="24" :md="14">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between">
              <div><h2 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)">最新待核查线索</h2><div class="tiny muted mt-8">规则引擎确定性匹配 · 蓝 / 黄 / 红三级分级</div></div>
              <el-button v-if="store.can('risk')" size="small" @click="router.push('/risk')">查看全部 <ChevronRight :size="13" style="margin-left:3px" /></el-button>
            </div>
          </template>
          <el-table :data="pending" style="width:100%" row-class-name="clickable-row" @row-click="() => store.can('risk') && router.push('/risk')">
            <el-table-column label="编号" width="90">
              <template #default="{ row }"><span class="num tiny">{{ row.id.slice(-6) }}</span></template>
            </el-table-column>
            <el-table-column label="客户">
              <template #default="{ row }"><span class="strong">{{ row.customer }}</span></template>
            </el-table-column>
            <el-table-column label="级别" width="110">
              <template #default="{ row }"><el-tag size="small" :type="levelTag[row.level]">{{ levelText[row.level] }} · {{ row.confidence }}</el-tag></template>
            </el-table-column>
            <el-table-column label="待核查线索" min-width="180">
              <template #default="{ row }"><span class="tiny" style="max-width:240px;display:inline-block">{{ row.title }}</span></template>
            </el-table-column>
            <el-table-column label="命中规则" min-width="130">
              <template #default="{ row }"><span class="tiny">{{ row.rules.length }} 条 · {{ row.rules.map((r) => r.id).join(' / ') }}</span></template>
            </el-table-column>
            <el-table-column label="状态" width="90">
              <template #default="{ row }"><el-tag size="small" type="info" effect="plain">{{ row.statusLabel }}</el-tag></template>
            </el-table-column>
            <template #empty>暂无数据</template>
          </el-table>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="10">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between">
              <div><h2 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)">事件总线</h2><div class="tiny muted mt-8">Redis Pub/Sub · 覆盖 {{ eventTypes.length }}/6 类跨 Agent 事件</div></div>
              <el-tag size="small" type="success"><Radio :size="11" style="margin-right:3px" /> LIVE</el-tag>
            </div>
          </template>
          <div style="padding:12px 18px 16px">
            <div class="row wrap mb-12" style="gap:5px">
              <el-tag v-for="t in eventTypes" :key="t" size="small" type="info" effect="plain" style="font-size:9.5px">{{ t }} × {{ eventCount(t) }}</el-tag>
            </div>
            <div v-for="(e, i) in notifications" :key="i" style="display:flex;gap:11px;padding:9px 0;border-bottom:1px dashed var(--border)">
              <div style="width:7px;height:7px;border-radius:50%;margin-top:6px;flex:0 0 7px" :style="{ background: e.color === 'red' ? '#dc2626' : e.color === 'orange' ? '#e08a0b' : e.color === 'yellow' ? '#c9a84c' : e.color === 'purple' ? '#7c3aed' : '#2f6bff' }"></div>
              <div style="flex:1;min-width:0">
                <div class="row between"><span class="tiny strong" style="font-family:monospace">{{ e.event }}</span><span class="tiny muted">{{ e.time }}</span></div>
                <div class="tiny muted mt-8" style="line-height:1.6">{{ e.detail }}</div>
              </div>
            </div>
            <div class="muted tiny mt-12" style="display:flex;align-items:center;gap:6px"><Clock3 :size="12" /> 最近更新 {{ notifications[0]?.time || '—' }} · 数据源：通知接口</div>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-alert type="warning" :closable="false" show-icon class="mt-16">
      <span>原型说明：本页及所有 Agent 页面均为可点击的高保真交互稿，数据与回答统一经 API 层获取（Mock / 真实后端双模式）。右上角的「演示身份」会联动权限与脱敏展示。</span>
    </el-alert>
  </div>
</template>
<style scoped>
.agent-link { width:100%; }
.agent-link :deep(.el-link__inner) { width:100%; }
.agent-icon { width:38px;height:38px;border-radius:10px;display:grid;place-items:center;margin-bottom:10px; }
.scenario-num { font-size:11px;font-weight:800;width:30px;height:30px;border-radius:8px;display:grid;place-items:center;flex:0 0 30px; }
.c-blue { background:var(--blue-soft);color:var(--blue); }
.c-red { background:var(--red-soft);color:var(--red); }
.c-orange { background:var(--amber-soft);color:var(--amber); }
.c-purple { background:var(--purple-soft);color:var(--purple); }
.c-green { background:var(--green-soft);color:var(--green); }
.steps { padding:2px 0 8px 16px;border-left:1px dashed var(--border);margin-left:22px; }
.step { padding:3px 0; }
.step-no { width:17px;height:17px;border-radius:50%;background:#eef2f7;color:#64748b;font-size:10px;display:grid;place-items:center;flex:0 0 17px; }
.step-label { flex:1;text-align:left; }
.step :deep(.el-button > span) { width:100%; }
:deep(.el-collapse-item__header) { height:auto;min-height:48px;padding:8px 0; }
/* Element Plus 微调：可点击表格行的指针样式 */
:deep(.clickable-row) { cursor: pointer; }
</style>
