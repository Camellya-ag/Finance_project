<script setup>
import { ref, computed, onMounted } from 'vue'
import {
  ShieldAlert, Search, Radio, FileWarning, CheckCircle2, XCircle,
  Clock3, Zap, AlertTriangle, Send,
} from 'lucide-vue-next'
import api from '../api/index.js'
// 仅验收用例数据；分级判断一律由 api.riskMonitor / 后端返回
import { ALERT_GRADE_CASES } from '../api/fixtures.js'
import { store } from '../store'

// 展示用元数据：仅用于文案与列名，不参与分级判断（分级结果来自后端）。
const RULE_VERSION = 'JR-AML-RULE-2024-001 V2.1'
const AML_RULES = [
  ['RW-001', '大额现金交易', '中风险', '单日累计现金交易 ≥ 50,000 元或等值 10,000 美元'],
  ['RW-002', '频繁小额交易', '中高风险', '7 日内交易 ≥ 20 笔且累计 ≥ 100,000 元，单笔低于报告线'],
  ['RW-003', '资金快进快出', '中高风险', '入账后 24 小时内转出 ≥ 90%，且转出 ≥ 50,000 元'],
  ['RW-004', '分散转入集中转出', '高风险', '5 日内 ≥ 5 个来源转入且转出 ≥ 200,000 元，集中度 ≥ 80%'],
  ['RW-005', '集中转入分散转出', '高风险', '5 日内单笔转入 ≥ 100,000 元，随后 3 日向 ≥ 5 个账户分散转出'],
  ['RW-006', '交易金额与客户身份严重不符', '中高风险', '单日交易 ≥ 申报年收入 × 3 且 ≥ 100,000 元'],
  ['RW-007', '短期内频繁开销户', '中风险', '30 日内开户 ≥ 3 次或开户后 30 日内销户 ≥ 2 次'],
  ['RW-008', '非正常时段大额交易', '低风险', '0:00–6:00 单笔 ≥ 100,000 元或单日累计 ≥ 200,000 元，且近 90 天无同类记录'],
  ['RW-009', '交易金额刻意规避报告标准', '中高风险', '30 日内 ≥ 5 笔“整数减 1”金额（49,999 / 199,999 等）'],
  ['RW-010', '关联方之间异常资金往来', '中高风险', '7 日内与同一对手方双向交易 ≥ 3 次且净额 < 总额 20%'],
  ['RW-011', '涉及高风险国家/地区的资金往来', '高风险', '对手方位于 FATF 黑名单/灰名单或 OFAC 制裁国家，且金额 ≥ 10,000 元'],
  ['RW-012', '基金产品频繁申购赎回', '中风险', '30 日内同一基金申购 ≥ 3 次且赎回 ≥ 3 次，单次持有 < 7 天'],
  ['RW-013', '政治公众人物（PEP）关联账户异常', '高风险', 'PEP 或关联人且单笔 ≥ 200,000 元、新增境外对手方或交易模式变化 > 50%'],
  ['RW-014', '非本人账户代付投资款', '中高风险', '申购资金来源账户名 ≠ 投资账户名且代付 ≥ 50,000 元'],
  ['RW-015', '身份信息变更后立即大额交易', '中风险', '关键身份信息变更后 72 小时内单笔 ≥ 100,000 元'],
  ['RW-016', '老年客户异常大额资金转出', '中高风险', '年龄 ≥ 65 且单笔转出 ≥ 100,000 元或 7 日累计 ≥ 200,000 元，且超过月均 3 倍'],
  ['RW-017', '新开户短期内大额交易', '中高风险', '开户后 30 日内单笔 ≥ 200,000 元或累计 ≥ 500,000 元'],
  ['RW-018', '多账户关联资金归集', '高风险', '同一证件/手机号/设备 ≥ 3 个账户 7 日归集 ≥ 300,000 元'],
  ['RW-019', '疑似涉赌/涉诈资金流转', '高风险', '小额入金 + 大额整数出金 + 20:00–02:00 集中入金，三项同时满足'],
  ['RW-020', '与离岸金融中心公司异常交易', '中高风险', '对手方注册于 BVI/开曼等地且金额 ≥ 100,000 元，客户非专业投资机构'],
].map(([id, name, risk, threshold]) => ({ id, name, risk, threshold }))
const RULE_MAP = Object.fromEntries(AML_RULES.map((r) => [r.id, r]))
const LEVEL_VIEW = {
  blue: { label: '蓝色', confidence: 0.4 },
  yellow: { label: '黄色', confidence: 0.65 },
  red: { label: '红色', confidence: 0.85 },
}
const EVENT_TYPES = [
  'risk_alert', 'profile_update', 'work_order_change',
  'knowledge_update', 'large_transaction', 'suspicious_intent',
]
const EVENT_FLOW = {
  risk_alert: { from: '风控 Agent', to: '投顾 / 客服 Agent' },
  profile_update: { from: '业务操作 Agent', to: '投顾 Agent' },
  work_order_change: { from: '风控 Agent', to: '工单系统' },
  knowledge_update: { from: '管理员', to: '客服 Agent' },
  large_transaction: { from: '业务操作 Agent', to: '风控 Agent' },
  suspicious_intent: { from: '客服 Agent', to: '风控 Agent' },
}
// 关注记录样例仅用于展示，业务数据不依赖它
const SUSPICIOUS_SAMPLE = {
  id: 'SUS20261204001', customer: '王建国', count: 3, keyword: '拆分转账 / 规避大额报告',
  time: '2026-12-04 14:36:10', note: '同一会话第 3 次询问转账限额，已发布 suspicious_intent',
}

const alerts = ref([])
const orders = ref([])
const eventFeed = ref([])
const toList = (data) => Array.isArray(data) ? data : (data?.items || [])

// 统一错误提示：覆盖 400/401/403/404/500 与业务码 1001–1005；401 由 API 层统一跳登录。
function apiFailed(res) {
  if (!res || res.code === 200) return false
  if (res.network_error) {
    store.notify(`网络异常：${res.message || '请稍后重试'} · trace_id: ${res.trace_id || '—'}`, 'error')
  } else {
    store.notify(`【${res.code || 500}】${res.message || '请求失败'} · trace_id: ${res.trace_id || '—'}`, 'error')
  }
  return true
}

async function loadAlerts() {
  const res = await api.riskAlerts({ page_size: 100 })
  if (apiFailed(res)) return
  alerts.value = toList(res.data)
}

async function loadOrders() {
  const res = await api.workOrders({ page_size: 100 })
  if (apiFailed(res)) return
  orders.value = toList(res.data)
  // 与工单页共享同一份响应式副本，供跨页演示同步
  store.workOrders = orders.value
}

async function loadEvents() {
  const res = await api.notifications()
  if (apiFailed(res)) return
  eventFeed.value = toList(res.data).map((n) => {
    const time = String(n.create_time || n.time || '').slice(11, 19) || '—'
    return {
      time, event: n.type, detail: n.detail,
      from: EVENT_FLOW[n.type]?.from || '系统', to: EVENT_FLOW[n.type]?.to || '事件总线',
    }
  })
}

onMounted(() => {
  loadAlerts()
  loadOrders()
  loadEvents()
})

const levelFilter = ref('all')
const statusFilter = ref('all')
const keyword = ref('')
const selected = ref(null)
const drawerOpen = ref(false)
const handleResult = ref('')
const scenario = ref('h1-no')
const gradeResult = ref(null)

// OQ-03 分级用例：分级由后端 api.riskMonitor 返回，页面不做判断
async function runGradeTest() {
  const results = []
  for (const c of ALERT_GRADE_CASES) {
    const res = await api.riskMonitor({ rule_ids: c.hits, has_history_30d: c.hasHistory30d })
    if (apiFailed(res)) return
    const actual = res.data?.level
    results.push({ ...c, actual, ok: actual === c.expect })
  }
  gradeResult.value = results
  const pass = results.filter((r) => r.ok).length
  store.notify(`预警分级用例：${pass} / ${results.length} 通过`, pass === results.length ? 'success' : 'error')
}

// 分级文案只用「红色/黄色/蓝色」，处置状态只前进
const levelTag = { red: 'danger', yellow: 'warning', blue: 'primary' }
const statusTag = { pending: 'danger', processing: 'warning', confirmed: 'success', excluded: 'info' }
const statusLabel = { pending: '未处理', processing: '处理中', confirmed: '已确认', excluded: '已排除' }
const EVENT_LABEL = {
  risk_alert: '风控预警', profile_update: '画像更新', work_order_change: '工单变更',
  knowledge_update: '知识库更新', large_transaction: '大额交易', suspicious_intent: '可疑意图',
}

// 9 个演示场景：命中 1/2/3/4 条 × 有无 30 天同类历史，再加单条 RW-011
const SCENARIOS = [
  { key: 'h1-no', label: '命中 1 条 · 无 30 天同类历史', hits: ['RW-001'], history: false },
  { key: 'h1-yes', label: '命中 1 条 · 有 30 天同类历史', hits: ['RW-001'], history: true },
  { key: 'h2-no', label: '命中 2 条 · 无 30 天同类历史', hits: ['RW-001', 'RW-002'], history: false },
  { key: 'h2-yes', label: '命中 2 条 · 有 30 天同类历史', hits: ['RW-001', 'RW-002'], history: true },
  { key: 'h3-no', label: '命中 3 条 · 无 30 天同类历史', hits: ['RW-001', 'RW-002', 'RW-003'], history: false },
  { key: 'h3-yes', label: '命中 3 条 · 有 30 天同类历史', hits: ['RW-001', 'RW-002', 'RW-003'], history: true },
  { key: 'h4-no', label: '命中 4 条 · 无 30 天同类历史', hits: ['RW-001', 'RW-002', 'RW-003', 'RW-005'], history: false },
  { key: 'h4-yes', label: '命中 4 条 · 有 30 天同类历史', hits: ['RW-001', 'RW-002', 'RW-003', 'RW-005'], history: true },
  { key: 'rw011', label: '单条 RW-011（高风险规则）', hits: ['RW-011'], history: false },
]

const counts = computed(() => ({
  all: alerts.value.length,
  red: alerts.value.filter((a) => a.level === 'red').length,
  yellow: alerts.value.filter((a) => a.level === 'yellow').length,
  blue: alerts.value.filter((a) => a.level === 'blue').length,
  pending: alerts.value.filter((a) => a.status === 'pending').length,
}))

const filtered = computed(() => alerts.value.filter((a) => {
  const okLevel = levelFilter.value === 'all' || a.level === levelFilter.value
  const okStatus = statusFilter.value === 'all' || a.status === statusFilter.value
  const okKeyword = !keyword.value || a.customer.includes(keyword.value) || a.id.includes(keyword.value)
  return okLevel && okStatus && okKeyword
}))

const ruleDistribution = computed(() => {
  const map = {}
  alerts.value.forEach((a) => a.rules.forEach((r) => { map[r.id] = (map[r.id] || 0) + 1 }))
  return Object.entries(map)
    .map(([id, n]) => ({ id, name: RULE_MAP[id]?.name || id, pct: Math.round(n / Math.max(alerts.value.length, 1) * 100) }))
    .sort((a, b) => b.pct - a.pct).slice(0, 5)
})

// 6 类事件：EVENT_TYPES 生成清单，eventFeed 由通知接口加载，store.events 为本次演示产生
const eventBoard = computed(() => EVENT_TYPES.map((type) => {
  const sample = eventFeed.value.find((e) => e.event === type)
  const live = store.events.filter((e) => (e.event_type || e.event) === type)
  return {
    type, label: EVENT_LABEL[type], sample, liveCount: live.length,
    demoCount: eventFeed.value.filter((e) => e.event === type).length,
  }
}))

const eventStream = computed(() => [
  ...store.events.map((e) => ({
    time: e.time, event: e.event_type || e.event,
    detail: e.payload ? JSON.stringify(e.payload) : '来自本页演示操作',
    from: '本页操作', to: '事件总线', live: true,
  })),
  ...eventFeed.value.map((e) => ({ ...e, live: false })),
])

const suspiciousFeed = computed(() => [
  { ...SUSPICIOUS_SAMPLE, live: false },
  ...store.events.filter((e) => (e.event_type || e.event) === 'suspicious_intent').map((e, i) => ({
    id: `EVT-${i}`, customer: e.payload?.customer_id || '—', count: e.payload?.count ?? '—',
    keyword: e.payload?.topic || '—', time: e.time,
    note: '同一会话第 3 次询问才生成关注记录，第 2 次不生成', live: true,
  })),
])

const timeline = computed(() => {
  if (!selected.value) return []
  const a = selected.value
  const started = ['processing', 'confirmed', 'excluded'].includes(a.status)
  const settled = ['confirmed', 'excluded'].includes(a.status)
  return [
    ['规则命中并持久化', a.time, true],
    ['广播 event:risk_alert', 'T+3s', true],
    a.workOrder ? [`创建工单 ${a.workOrder}`, 'T+5s', true] : ['可疑意图来源，无关联工单', '—', true],
    ['风控专员初审', started ? '已完成' : '待处理', started],
    [`处置结论（${a.statusLabel}）`, settled ? (a.handleResult || '—') : '待填写', settled],
    ['可疑上报（模拟）', a.reportStatus, a.reportStatus === '模拟报送'],
  ]
})

const canHandle = computed(() => selected.value && ['pending', 'processing'].includes(selected.value.status))
const isFinal = computed(() => selected.value && ['confirmed', 'excluded'].includes(selected.value.status))

function publish(type, payload) {
  // store.publishEvent 为共享模块，容忍其异常以保证演示不中断
  try {
    store.publishEvent(type, payload)
  } catch {
    store.events.unshift({
      time: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
      event_type: type, event: type, payload, trace_id: `tr-${Date.now()}`,
    })
  }
}

function open(alert) {
  selected.value = alert
  handleResult.value = alert.handleResult || ''
  drawerOpen.value = true
}

const find = (id) => alerts.value.find((a) => a.id === id)

async function startProcessing() {
  const a = find(selected.value?.id)
  if (!a || a.status !== 'pending') return
  const res = await api.riskHandle(a.id, { action: 'start', handle_result: '' })
  if (apiFailed(res)) return
  Object.assign(a, res.data)
  a.statusLabel = statusLabel[a.status] || a.statusLabel
  store.recordAudit('risk_alert_start', { alertId: a.id }, '待核查线索进入处理中')
  publish('risk_alert', { alert_id: a.id, alert_level: a.level, status: a.status })
  store.notify('待核查线索已标记为处理中')
}

async function settle(status) {
  const a = find(selected.value?.id)
  if (!a || !['pending', 'processing'].includes(a.status)) return
  if (!handleResult.value.trim()) {
    store.notify('请先填写「处理结论」，确认或排除时必填', 'error')
    return
  }
  const action = status === 'confirmed' ? 'confirm' : 'dismiss'
  const res = await api.riskHandle(a.id, { action, handle_result: handleResult.value.trim() })
  if (apiFailed(res)) return
  Object.assign(a, res.data)
  a.statusLabel = statusLabel[a.status] || a.statusLabel

  // 演示用跨页同步：关联工单进入待审核（工单状态机的合法性以工单页 API 为准）
  if (a.workOrder) {
    const o = orders.value.find((x) => x.id === a.workOrder)
    if (o && !o.systemClosed && !['已完成', '已驳回', '待审核'].includes(o.status)) {
      const from = o.status
      o.status = '待审核'
      o.flow_log = [...(o.flow_log || []), {
        time: new Date().toLocaleString('zh-CN', { hour12: false }).replace(/\//g, '-'),
        from, to: '待审核', action: 'submit', role: store.role,
        user: store.user?.name || '风控专员', note: `预警 ${a.id} 已${a.statusLabel}`,
      }]
      publish('work_order_change', { order_id: o.id, old_status: from, new_status: '待审核' })
    }
  }
  store.recordAudit('risk_alert_handle', { alertId: a.id, status, handleResult: a.handleResult },
    `待核查线索已${a.statusLabel}`, '200')
  publish('risk_alert', { alert_id: a.id, alert_level: a.level, status: a.status })
  store.notify(`待核查线索已${a.statusLabel}${a.workOrder ? '，关联工单进入待审核' : ''}`)
  drawerOpen.value = false
}

async function report() {
  const a = find(selected.value?.id)
  if (!a || a.status !== 'confirmed') {
    store.notify('仅「已确认」的待核查线索可执行模拟报送', 'error')
    return
  }
  if (a.reportStatus === '模拟报送') {
    store.notify('该线索已生成模拟报送状态')
    return
  }
  const res = await api.riskHandle(a.id, { action: 'report', handle_result: a.handleResult || '' })
  if (apiFailed(res)) return
  Object.assign(a, res.data)
  a.statusLabel = statusLabel[a.status] || a.statusLabel
  store.recordAudit('risk_report', { alertId: a.id }, '生成模拟报送状态（未对接真实监管渠道）')
  publish('risk_alert', { alert_id: a.id, report_status: a.reportStatus })
  store.notify('已生成「模拟报送」状态，未对接真实监管渠道')
}

async function simulate() {
  const s = SCENARIOS.find((x) => x.key === scenario.value) || SCENARIOS[0]
  // 命中条数与 30 天历史交由后端分级，页面只展示返回结果
  const res = await api.riskMonitor({ rule_ids: s.hits, has_history_30d: s.history })
  if (apiFailed(res)) return
  const level = res.data?.level || 'blue'
  const view = LEVEL_VIEW[level] || LEVEL_VIEW.blue
  const rules = s.hits.map((id) => ({
    id, name: RULE_MAP[id]?.name || id, hit: RULE_MAP[id]?.threshold || '—', ruleVersion: RULE_VERSION,
  }))
  const time = new Date().toLocaleString('zh-CN', { hour12: false }).replace(/\//g, '-')
  const id = res.data?.alert_id || `ALT${Date.now()}`
  const desc = `模拟交易命中 ${s.hits.length} 条规则，${view.label}待核查线索。`
  const orderRes = await api.workorderCreate({
    title: '客户陈秀兰待核查线索跟进（模拟交易）', type: '风险核查', subType: '可疑交易上报',
    customer: '陈秀兰', customerId: 'B', priority: '紧急', submitter: store.user?.name || '徐涛',
    source: id, desc,
  })
  if (apiFailed(orderRes)) return
  const workOrder = orderRes.data?.id || ''
  if (orderRes.data) {
    orderRes.data.flow_log = [{ time, from: '', to: '待处理', action: 'create', user: 'system', note: '由预警自动创建' }]
    orders.value.unshift(orderRes.data)
  }
  const alert = {
    id, customerId: 'B', customer: '陈秀兰', level, levelLabel: view.label,
    confidence: view.confidence, hits: s.hits.length, hasHistory30d: s.history,
    ruleVersion: RULE_VERSION,
    title: `待核查线索：模拟交易命中 ${s.hits.length} 条规则，需人工核查`,
    time, amount: '720,000.00', status: 'pending', statusLabel: statusLabel.pending,
    rules, workOrder, source: 'rule_engine', reportStatus: '未上报',
    trace: res.trace_id, handleResult: '',
  }
  alerts.value.unshift(alert)
  publish('risk_alert', {
    alert_id: id, alert_level: level, confidence: view.confidence,
    rule_ids: s.hits, alert_source: 'rule_engine',
  })
  store.notify(`模拟交易已触发：${view.label}待核查线索 · 置信度 ${view.confidence}`)
  open(alert)
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">风控监测 Agent</h1>
        <p class="page-desc">{{ AML_RULES.length }} 条反洗钱规则 · 待核查线索分级 · 先持久化后广播 · 一步处置</p>
      </div>
      <div class="page-actions">
        <el-tag size="small" type="success"><Radio :size="12" style="margin-right:3px" /> event:risk_alert 已订阅</el-tag>
        <el-select v-model="scenario" title="选择模拟交易场景" style="width:230px">
          <el-option v-for="s in SCENARIOS" :key="s.key" :value="s.key" :label="s.label" />
        </el-select>
        <el-button @click="runGradeTest"><FileWarning :size="14" style="margin-right:3px" /> 分级用例</el-button>
        <el-button type="primary" @click="simulate"><Zap :size="14" style="margin-right:3px" /> 模拟交易触发</el-button>
      </div>
    </div>
    <el-card v-if="gradeResult" class="mb-16" shadow="never">
      <template #header>
        <div class="row between" style="gap:12px;flex-wrap:wrap">
          <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><FileWarning :size="15" /> OQ-03 预警分级验收</h3>
          <el-tag size="small" :type="gradeResult.every((r) => r.ok) ? 'success' : 'danger'">{{ gradeResult.filter((r) => r.ok).length }} / {{ gradeResult.length }} 通过</el-tag>
        </div>
      </template>
      <el-row :gutter="16" style="row-gap:16px">
        <el-col v-for="(r, i) in gradeResult" :key="i" :xs="24" :md="12">
          <div class="row between" style="padding:5px 0;border-bottom:1px dashed var(--border)">
            <span class="tiny" :style="{ color: r.ok ? '#166534' : '#b91c1c' }">{{ r.ok ? '✓' : '✗' }} {{ r.name }}</span>
            <span class="tiny muted">{{ r.actual }} / 期望 {{ r.expect }}</span>
          </div>
        </el-col>
      </el-row>
    </el-card>
    <el-row :gutter="16" class="mb-16" style="row-gap:16px">
      <el-col v-for="s in [
        { label: '线索总数', value: counts.all, color: '#1e293b' },
        { label: '红色', value: counts.red, color: '#dc2626' },
        { label: '黄色', value: counts.yellow, color: '#e08a0b' },
        { label: '蓝色', value: counts.blue, color: '#2f6bff' },
        { label: '待处理', value: counts.pending, color: '#7c3aed' },
        ]" :key="s.label" :xs="24" :md="4" class="summary-column">
        <el-card shadow="never">
          <div class="row between"><span class="small muted">{{ s.label }}</span><span :style="{ width: 8, height: 8, borderRadius: '50%', background: s.color }"></span></div>
          <div style="font-size:26px;font-weight:700;margin-top:10px;color:var(--navy-900)">{{ s.value }}</div>
          <div class="tiny muted mt-8">分级口径：命中条数 + 30 天同类历史 + 规则就高</div>
        </el-card>
      </el-col>
    </el-row>
    <el-row :gutter="16" style="row-gap:16px">
      <el-col :xs="24" :md="15">
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <div>
                <h2 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><ShieldAlert :size="16" /> 待核查线索</h2>
                <div class="tiny muted" style="margin-top:4px">分级：1 条且无历史→蓝 · 2–3 条或 1 条加历史→黄 · ≥4 条或 ≥3 条加历史→红，再与规则等级就高</div>
              </div>
              <div class="row wrap">
                <el-radio-group v-model="levelFilter" size="small">
                  <el-radio-button v-for="l in [['all','全部'],['red','红色'],['yellow','黄色'],['blue','蓝色']]" :key="l[0]" :value="l[0]">{{ l[1] }}</el-radio-button>
                </el-radio-group>
                <el-select v-model="statusFilter" style="width:110px">
                  <el-option value="all" label="全部状态" />
                  <el-option value="pending" label="未处理" />
                  <el-option value="processing" label="处理中" />
                  <el-option value="confirmed" label="已确认" />
                  <el-option value="excluded" label="已排除" />
                </el-select>
              </div>
            </div>
          </template>
          <div style="padding-bottom:12px;border-bottom:1px solid var(--border)">
            <el-input v-model="keyword" placeholder="搜索客户或线索编号" clearable style="max-width:300px">
              <template #prefix><Search :size="14" /></template>
            </el-input>
          </div>
          <el-table :data="filtered" style="width:100%" :row-style="{ cursor: 'pointer' }" @row-click="open">
            <el-table-column label="线索编号">
              <template #default="{ row }"><span class="num tiny">{{ row.id }}</span></template>
            </el-table-column>
            <el-table-column label="客户">
              <template #default="{ row }"><span class="strong">{{ store.isStaff ? row.customer : row.customer.slice(0, 1) + '**' }}</span></template>
            </el-table-column>
            <el-table-column label="级别">
              <template #default="{ row }"><el-tag size="small" :type="levelTag[row.level]">{{ row.levelLabel }}</el-tag></template>
            </el-table-column>
            <el-table-column label="命中规则">
              <template #default="{ row }"><span class="num">{{ row.rules.length }}</span> 条 · <span class="tiny">{{ row.rules[0]?.id }}</span></template>
            </el-table-column>
            <el-table-column label="金额" align="right">
              <template #default="{ row }"><span class="num">¥{{ store.isStaff ? row.amount : '***' }}</span></template>
            </el-table-column>
            <el-table-column label="状态">
              <template #default="{ row }"><el-tag size="small" :type="statusTag[row.status]">{{ row.statusLabel }}</el-tag></template>
            </el-table-column>
            <el-table-column width="80">
              <template #default="{ row }"><el-button size="small" @click.stop="open(row)">详情</el-button></template>
            </el-table-column>
            <template #empty><el-empty :image-size="64" description="暂无符合条件的待核查线索" /></template>
          </el-table>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="9">
        <el-row :gutter="16" style="row-gap:16px">
          <el-col :xs="24" :md="24">
            <el-card shadow="never">
              <template #header>
                <div class="row between" style="gap:12px;flex-wrap:wrap">
                  <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Radio :size="15" /> 事件总线（6 类）</h3>
                  <el-tag size="small" type="info" effect="plain">{{ EVENT_TYPES.length }} 类 · {{ store.events.length }} 条本次事件</el-tag>
                </div>
              </template>
              <div v-for="e in eventBoard" :key="e.type" style="padding:8px 0;border-bottom:1px dashed var(--border)">
                <div class="row between">
                  <b class="tiny" style="font-family:monospace">{{ e.type }}</b>
                  <span class="tiny muted">{{ e.label }} · 示例 {{ e.demoCount }} / 本次 {{ e.liveCount }}</span>
                </div>
                <div class="tiny muted mt-8">{{ e.sample ? `${e.sample.from} → ${e.sample.to}：${e.sample.detail}` : '本次演示暂未触发，可从页面操作产生' }}</div>
              </div>
              <div class="tiny muted mt-12">最近事件流（本次操作优先）</div>
              <div v-for="(e, i) in eventStream.slice(0, 5)" :key="i" class="tiny mt-8" style="color:var(--text-secondary)">
                <el-tag size="small" type="info" effect="plain">{{ e.event }}</el-tag> {{ e.time }} · {{ e.detail }}
              </div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="24">
            <el-card shadow="never">
              <template #header>
                <div class="row between" style="gap:12px;flex-wrap:wrap">
                  <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><FileWarning :size="15" /> 客户关注记录</h3>
                  <el-tag size="small" color="#f2ecff" style="color:#7c3aed;border-color:#e3d5ff">suspicious_intent</el-tag>
                </div>
              </template>
              <div class="tiny muted mb-12">同一会话第 3 次询问转账限额 / 拆分转账 / 规避大额报告才生成，第 2 次不生成。</div>
              <div v-for="r in suspiciousFeed" :key="r.id" style="padding:9px 0;border-bottom:1px dashed var(--border)">
                <div class="row between"><b class="small">{{ r.customer }}</b><span class="tiny muted">{{ r.time }}</span></div>
                <div class="tiny mt-8">{{ r.keyword }} · 第 {{ r.count }} 次询问 · {{ r.id }}</div>
                <div class="tiny muted mt-8">{{ r.note }}</div>
              </div>
              <el-empty v-if="!suspiciousFeed.length" :image-size="64" description="暂无客户关注记录" />
            </el-card>
          </el-col>
          <el-col :xs="24" :md="24">
            <el-card shadow="never">
              <template #header>
                <div class="row between" style="gap:12px;flex-wrap:wrap">
                  <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><FileWarning :size="15" /> 规则命中分布</h3>
                  <el-tag size="small" type="info" effect="plain">规则库 {{ AML_RULES.length }} 条</el-tag>
                </div>
              </template>
              <div v-for="r in ruleDistribution" :key="r.id" class="mb-16">
                <div class="row between tiny" style="margin-bottom:8px"><span>{{ r.id }} {{ r.name }}</span><b>{{ r.pct }}%</b></div>
                <el-progress :percentage="r.pct" :show-text="false" :stroke-width="6" :color="r.pct >= 60 ? '#dc2626' : '#94a3b8'" />
              </div>
              <el-empty v-if="!ruleDistribution.length" :image-size="64" description="暂无命中记录" />
            </el-card>
          </el-col>
        </el-row>
      </el-col>
    </el-row>
    <el-drawer v-model="drawerOpen" title="待核查线索详情" size="min(520px, 100%)">
      <template v-if="selected">
        <div style="padding:0 0 10px">
          <div class="row"><el-tag size="small" :type="levelTag[selected.level]">{{ selected.levelLabel }}</el-tag><el-tag size="small" :type="statusTag[selected.status]">{{ selected.statusLabel }}</el-tag><el-tag size="small" type="info" effect="plain">置信度 {{ selected.confidence }}</el-tag></div>
          <h2 style="font-size:17px;margin:10px 0 4px;color:var(--navy-900)">{{ selected.title }}</h2>
          <div class="tiny muted">{{ selected.id }} · {{ selected.time }} · 规则版本 {{ selected.ruleVersion || RULE_VERSION }}</div>
        </div>
        <el-row :gutter="16" class="mb-16" style="row-gap:16px">
          <el-col :xs="24" :md="12">
            <el-card shadow="never">
              <div class="tiny muted">客户</div>
              <div class="strong mt-8">{{ selected.customer }}</div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="12">
            <el-card shadow="never">
              <div class="tiny muted">交易金额</div>
              <div class="strong mt-8">¥{{ selected.amount }}</div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="12">
            <el-card shadow="never">
              <div class="tiny muted">30 天历史窗口</div>
              <div class="strong mt-8">{{ selected.hasHistory30d ? '存在同类历史' : '无同类历史' }}</div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="12">
            <el-card shadow="never">
              <div class="tiny muted">关联工单</div>
              <div class="strong mt-8 tiny">{{ selected.workOrder || '无（可疑意图来源）' }}</div>
            </el-card>
          </el-col>
        </el-row>
        <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0 0 12px;color:var(--navy-900)"><AlertTriangle :size="15" /> 命中规则（{{ selected.rules.length }}）</h3>
        <el-card v-for="r in selected.rules" :key="r.id" class="mb-12" style="border-left:3px solid #dc2626" shadow="never">
          <template #header>
            <div class="row between">
              <b class="small">{{ r.id }} · {{ r.name }}</b>
              <el-tag size="small" type="info" effect="plain">{{ RULE_MAP[r.id]?.risk || '命中' }}</el-tag>
            </div>
          </template>
          <div class="tiny muted mt-8">命中依据：{{ r.hit }}</div>
          <div class="tiny muted mt-8">规则版本：{{ r.ruleVersion || RULE_VERSION }}</div>
        </el-card>
        <el-card class="mt-24" shadow="never">
          <template #header>
            <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)">
              <Clock3 :size="15" />
              处置流转
            </h3>
          </template>
          <div v-for="(s, i) in timeline" :key="i" class="row" style="align-items:flex-start;padding:7px 0">
            <CheckCircle2 v-if="s[2]" :size="15" color="#16a34a" style="flex:0 0 15px;margin-top:2px" />
            <Clock3 v-else :size="15" color="#cbd5e1" style="flex:0 0 15px;margin-top:2px" />
            <div style="flex:1"><div class="small strong">{{ s[0] }}</div><div class="tiny muted">{{ s[1] }}</div></div>
          </div>
        </el-card>
        <el-alert class="mt-16" type="info" :closable="false">
          <template #title><span style="font-size:11.5px">待核查线索不等于可疑交易结论，也不等于已报送；模拟报送仅记录状态。演示简化，业务上应有独立复核。</span></template>
        </el-alert>
        <div class="mt-24">
          <div style="font-size:12px;font-weight:600;color:var(--text-secondary);margin-bottom:7px">处理结论（确认或排除必填）</div>
          <el-input v-model="handleResult" type="textarea" :rows="3" :disabled="isFinal" placeholder="填写核查依据与处理结论…" />
        </div>
        <div class="row wrap mt-16" style="gap:8px">
          <el-button v-if="selected.status === 'pending'" type="primary" @click="startProcessing"><Clock3 :size="14" style="margin-right:3px" /> 标记处理中</el-button>
          <template v-if="canHandle">
            <el-button type="danger" plain @click="settle('confirmed')"><CheckCircle2 :size="14" style="margin-right:3px" /> 确认线索</el-button>
            <el-button @click="settle('excluded')"><XCircle :size="14" style="margin-right:3px" /> 排除线索</el-button>
          </template>
          <el-button v-if="selected.status === 'confirmed'" @click="report"><Send :size="14" style="margin-right:3px" /> {{ selected.reportStatus === '模拟报送' ? '已模拟报送' : '模拟报送' }}</el-button>
          <span v-if="isFinal" class="tiny muted">已{{ selected.statusLabel }}，状态不可再修改</span>
        </div>
        <div class="tiny muted mt-12">trace_id: {{ selected.trace }} · 报送状态：{{ selected.reportStatus }} · 置信度 {{ selected.confidence }}</div>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
@media (min-width: 992px) {
  .summary-column { flex: 0 0 20%; max-width: 20%; }
}
</style>
