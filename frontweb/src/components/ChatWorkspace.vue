<script setup>
import { ref, nextTick, defineProps, defineExpose, defineEmits, computed, onUnmounted, onMounted } from 'vue'
import {
  FileText, Send, RotateCcw, ShieldAlert, CheckCircle2, Copy, Bot,
} from 'lucide-vue-next'
import api, { USE_MOCK } from '../api/index.js'
import { store } from '../store.js'
import EChart from './EChart.vue'

// ---------- 图表辅助：金额按字符串展示，只有画图时才转数字 ----------
function num(v) {
  if (v == null || v === '') return null
  const n = Number(String(v).replace(/,/g, ''))
  return Number.isFinite(n) ? n : null
}

function donutOption(items, nameKey, valueKey) {
  const data = items
    .map((it) => ({ name: String(it[nameKey] ?? '未知'), value: num(it[valueKey]) }))
    .filter((d) => d.value != null && d.value > 0)
  return {
    tooltip: { trigger: 'item', valueFormatter: (v) => Number(v).toLocaleString('zh-CN') + ' 元' },
    legend: { bottom: 0, type: 'scroll', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 11 } },
    series: [{
      type: 'pie',
      radius: ['42%', '68%'],
      center: ['50%', '44%'],
      avoidLabelOverlap: true,
      itemStyle: { borderRadius: 4, borderColor: '#fff', borderWidth: 1 },
      label: { formatter: '{d}%', fontSize: 11 },
      data,
    }],
  }
}

function piePercentOption(items, nameKey, valueKey) {
  const data = items.map((it) => ({ name: String(it[nameKey] ?? '未知'), value: num(it[valueKey]) })).filter((d) => d.value != null && d.value > 0)
  return {
    tooltip: { trigger: 'item', valueFormatter: (v) => Number(v).toFixed(2) + '%' },
    legend: { bottom: 0, type: 'scroll', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 11 } },
    series: [{
      type: 'pie',
      radius: ['42%', '68%'],
      center: ['50%', '44%'],
      itemStyle: { borderRadius: 4, borderColor: '#fff', borderWidth: 1 },
      label: { formatter: '{b} {d}%', fontSize: 11 },
      data,
    }],
  }
}

// SQL 结果能不能画图："1 列分类 + 1 列以上数值"且行数 2–30 才画。
// 分类列 = 行内值不全为数值的列。非首列多出的分类列只能是首列的重复/细分（前缀包含，
// 如 risk_level_code=C1 是 risk_level=保守型 的层级），否则是明细行形状，不画图。
// 数值判断只用于决定画不画图，不改数据本身。
function sqlChartable(columns, rows) {
  if (!Array.isArray(columns) || columns.length < 2 || !Array.isArray(rows)) return null
  if (rows.length < 2 || rows.length > 30) return null
  const isNumericCol = (ci) => rows.every((row) => num(row[ci]) != null)
  const numericCols = []
  const catCols = []
  for (let ci = 0; ci < columns.length; ci++) {
    if (isNumericCol(ci)) numericCols.push(ci)
    else catCols.push(ci)
  }
  // 首列必须是分类列，数值列至少 1 个
  if (catCols[0] !== 0 || !numericCols.length) return null
  // 其余分类列（如果有）必须与首列逐行一一对应（双向都成立，如同一维度的编码与名称）；
  // 单向依赖的明细行形状（如流水号唯一、客户名重复）不画图
  const redundant = catCols.slice(1).every((ci) => {
    const fwd = new Map()
    const rev = new Map()
    return rows.every((row) => {
      const k = String(row[0] ?? '')
      const v = String(row[ci] ?? '')
      if (!fwd.has(k)) fwd.set(k, v)
      if (!rev.has(v)) rev.set(v, k)
      return fwd.get(k) === v && rev.get(v) === k
    })
  })
  if (!redundant) return null
  const categories = rows.map((row) => String(row[0] ?? '—'))
  const series = numericCols.map((ci) => ({ name: String(columns[ci]), values: rows.map((row) => num(row[ci])) }))
  return { categories, series }
}

function sqlBarOption({ categories, series }) {
  return {
    tooltip: { trigger: 'axis' },
    legend: series.length > 1 ? { bottom: 0, type: 'scroll', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 11 } } : undefined,
    grid: { left: 8, right: 12, top: 16, bottom: series.length > 1 ? 30 : 6, containLabel: true },
    xAxis: { type: 'category', data: categories, axisLabel: { fontSize: 10, interval: 0, rotate: categories.some((c) => c.length > 5) ? 30 : 0 } },
    yAxis: { type: 'value', axisLabel: { fontSize: 10 } },
    series: series.map((s) => ({
      type: 'bar',
      name: s.name,
      data: s.values,
      barMaxWidth: 32,
      itemStyle: { borderRadius: [3, 3, 0, 0] },
    })),
  }
}

function sqlPieOption({ categories, series }) {
  const s = series[0]
  return {
    tooltip: { trigger: 'item' },
    legend: { bottom: 0, type: 'scroll', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 11 } },
    series: [{
      type: 'pie',
      radius: ['42%', '68%'],
      center: ['50%', '44%'],
      itemStyle: { borderRadius: 4, borderColor: '#fff', borderWidth: 1 },
      label: { formatter: '{b} {d}%', fontSize: 11 },
      data: categories.map((name, i) => ({ name, value: s.values[i] })),
    }],
  }
}

const props = defineProps({
  agentName: { type: String, required: true },
  agentSubtitle: { type: String, default: '' },
  icon: { type: [Object, Function], default: Bot },
  color: { type: String, default: '#2f6bff' },
  initialMessages: { type: Array, default: () => [] },
  suggestions: { type: Array, default: () => [] },
  // 页面只声明 Agent 类型，业务判断全部由后端（或 Mock 实现）完成
  agentType: { type: String, default: 'customer' },
  // 兼容旧页面：仍在传 responder 时忽略它，避免模板报警告
  responder: { type: Function, default: null },
  placeholder: { type: String, default: '输入问题，按 Enter 发送…' },
  // 员工代客户咨询：真实模式下传 customer_id（投顾等场景），不传给本人提问
  customerId: { type: [Number, String], default: null },
})
const emit = defineEmits(['confirm', 'decline', 'session-change', 'final-data', 'stream-error', 'alert-open'])

const MAX_ROUNDS = 20
function newSessionId() { return crypto.randomUUID() }
const storageKey = 'jr_chat_' + (USE_MOCK ? 'mock' : 'live') + '_' + (store.user?.id || store.user?.username) + '_' + props.agentType
const savedSession = USE_MOCK ? null : sessionStorage.getItem(storageKey)
const sessionId = ref(savedSession || newSessionId())
const messages = ref(structuredClone(props.initialMessages))
let activeController = null
const restoring = ref(false)
let disposed = false
const input = ref('')
const typing = ref(false)
const streaming = ref(false)
const bodyEl = ref(null)
const truncated = ref(false)
const nowTs = ref(Date.now())
const timer = setInterval(() => { nowTs.value = Date.now() }, 1000)
onUnmounted(() => {
  disposed = true
  clearInterval(timer)
  activeController?.abort()
})

const now = () => new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
let seq = 100
const nextId = () => `m${++seq}`
const rounds = computed(() => messages.value.filter((m) => m.role === 'user').length)

async function scrollBottom() {
  await nextTick()
  if (bodyEl.value) bodyEl.value.scrollTop = bodyEl.value.scrollHeight
}

function enforceLimit() {
  const users = messages.value.filter((m) => m.role === 'user')
  if (users.length <= MAX_ROUNDS) return
  const keepIds = new Set(users.slice(-MAX_ROUNDS).map((m) => m.id))
  const firstKeep = messages.value.findIndex((m) => keepIds.has(m.id))
  messages.value = messages.value.slice(Math.max(0, firstKeep - 1))
  truncated.value = true
}

function pushAssistant(blocks, time) {
  messages.value.push({ id: nextId(), role: 'assistant', time: time || now(), blocks })
  scrollBottom()
}

// 读取真实 SSE（Mock 模式下由 mockChatStream 模拟同样的事件序列）。
// delta 逐段累加实现打字机效果；final 里服务端下发的 display_blocks 直接按纯文本渲染。
// extra.confirmToken 只在业务操作页点"确认"卡片时携带（API 第五节：对话入口的二次确认）。
async function send(text, extra) {
  const query = (text ?? input.value).trim()
  if (!query || typing.value || streaming.value || restoring.value) return
  if (query.length > 2000) { store.notify('问题不能超过 2000 字', 'error'); return }
  input.value = ''
  messages.value.push({ id: nextId(), role: 'user', time: now(), blocks: [{ type: 'text', content: query }] })
  enforceLimit()
  typing.value = true
  scrollBottom()

  messages.value.push({ id: nextId(), role: 'assistant', time: now(), blocks: [], streamed: true, streaming: true, completed: false })
  const msg = messages.value[messages.value.length - 1]
  streaming.value = true
  let fullText = ''
  const requestSession = sessionId.value
  activeController = new AbortController()
  if (!USE_MOCK) sessionStorage.setItem(storageKey, requestSession)

  const liveCustomerId = props.customerId === '' || props.customerId == null ? null : Number(props.customerId)
  const payload = {
    agent_type: props.agentType,
    session_id: sessionId.value,
    message: query,
    ...(USE_MOCK ? { customer_id: store.customerId, role: store.role, user_name: store.user?.name || '' } : {}),
    ...(USE_MOCK || !Number.isFinite(liveCustomerId) ? {} : { customer_id: liveCustomerId }),
    ...(extra?.confirmToken ? { confirm_token: extra.confirmToken } : {}),
    context: { page: props.agentType },
  }

  try {
    await api.chatStream(payload, (evt) => {
      if (disposed || requestSession !== sessionId.value) return
      const d = evt.data || {}
      if (evt.event === 'delta') {
        fullText += String(d.text || '')
        msg.blocks = [{ type: 'text', content: fullText }]
        typing.value = false
        scrollBottom()
      } else if (evt.event === 'final') {
        emit('final-data', d)
        if (USE_MOCK && Array.isArray(d.display_blocks) && d.display_blocks.length) {
          msg.blocks = d.display_blocks
        } else {
          if (d.reply) fullText = d.reply
          msg.blocks = fullText ? [{ type: 'text', content: fullText }] : []
          const sources = d.fallback ? [] : (d.source_references || d.sources || [])
          if (sources.length) msg.blocks.push({ type: 'sources', items: sources.map((r) => ({ ...r, name: r.title && r.source ? `${r.title} · ${r.source}` : (r.title || r.source || '知识来源') })) })
          // 数据分析 Agent：final 带实际执行的 SQL 与查询结果，解读已在正文里流式输出
          if (d.sql || d.query_result) {
            const columns = d.query_result?.columns || []
            const rows = d.query_result?.rows || []
            const chartable = sqlChartable(columns, rows)
            msg.blocks.push({
              type: 'sql',
              sql: d.sql || '',
              columns,
              rows,
              rowCount: d.query_result?.total_rows ?? rows.length,
              limited: Boolean(d.query_result?.truncated),
              cacheHit: d.cached,
              // 分类 + 数值、2–30 行时在表格上方加图表，柱状/饼图可切换，默认柱状
              chartable: chartable || null,
              chartType: chartable ? 'bar' : '',
            })
          }
          // 客服 Agent：交易进度明细，字段同 API 2.7，金额、份额是字符串
          if (Array.isArray(d.transactions) && d.transactions.length) {
            msg.blocks.push({ type: 'transactions', items: d.transactions })
          }
          // 投顾 Agent 专有字段（FR-405/FR-803）：结构化结果全部由服务端算好，页面只展示
          if (Array.isArray(d.recommendations)) {
            msg.blocks.push({
              type: 'recommend',
              items: d.recommendations,
              reasoning: d.reasoning || '',
              riskAlertNotice: d.risk_alert_notice || '',
              reasonCode: d.reason_code || '',
              ruleVersion: d.rule_version || '',
            })
          }
          if (Array.isArray(d.holdings)) {
            msg.blocks.push({
              type: 'holdings',
              items: d.holdings,
              industries: Array.isArray(d.industry_distribution) ? d.industry_distribution : [],
              markets: Array.isArray(d.markets) ? d.markets : [],
            })
          }
          if (d.allocation && d.allocation.ratios) {
            msg.blocks.push({ type: 'allocation', riskLevelCode: d.allocation.risk_level_code || '', ratios: d.allocation.ratios })
          }
          if (d.entities) {
            msg.blocks.push({
              type: 'compareInfo',
              entities: d.entities,
              commonHoldings: Array.isArray(d.common_holdings) ? d.common_holdings : [],
              graphFacts: d.graph_facts ?? 0,
              vectorHits: d.vector_hits ?? 0,
            })
          }
          // 业务操作 Agent 专有字段（API 2.2/第四节）：按 status 追加结构化块。
          // need_more_info 的正文就是追问，不额外加块；rejected 的正文就是原因，红色块只补 code。
          if (props.agentType === 'operator' && d.status === 'need_disambiguation' && Array.isArray(d.candidates) && d.candidates.length) {
            msg.blocks.push({ type: 'opCandidates', items: d.candidates })
          }
          if (props.agentType === 'operator' && d.status === 'pending_confirm' && d.pending_confirm) {
            msg.blocks.push({
              type: 'opConfirm',
              summary: d.pending_confirm.summary || '',
              token: d.pending_confirm.confirm_token || '',
              expiresAt: Date.parse(d.pending_confirm.expires_at || '') || 0,
              params: opParamRows(d.params),
              acted: false,
            })
          }
          if (props.agentType === 'operator' && d.status === 'accepted' && d.result) {
            msg.blocks.push({
              type: 'opResult',
              action: d.action || '',
              transactionNo: d.result.transaction_no || '',
              transactionStatus: d.result.transaction_status || '',
              confirmDate: d.result.confirm_date || '',
              workOrderNo: d.result.work_order_no || '',
              params: opParamRows(d.params),
            })
          }
          if (props.agentType === 'operator' && d.status === 'rejected') {
            msg.blocks.push({ type: 'opRejected', reason: fullText, code: d.code })
          }
          // 风控 Agent 专有字段（API 2.8/D7）：alerts 是列表（数组）或详情（对象），handled 是处置结果。
          // 列表行可点开详情（emit 给页面）；编号掩码以结构化字段为准。
          if (props.agentType === 'risk' && d.alerts) {
            msg.blocks.push({
              type: 'riskAlerts',
              detail: Array.isArray(d.alerts) ? null : d.alerts,
              items: Array.isArray(d.alerts) ? d.alerts : [],
            })
          }
          if (props.agentType === 'risk' && d.handled) {
            msg.blocks.push({ type: 'riskHandled', result: d.handled })
          }
        }
      } else if (evt.event === 'error') {
        emit('stream-error', { code: d.code ?? 500, message: d.message || '请求失败', trace_id: d.trace_id || '' })
        const fallback = d.reply || d.data?.reply
        msg.blocks = fallback
          ? [{ type: 'text', content: fallback }]
          : [{ type: 'danger', content: '【' + (d.code || 500) + '】' + (d.message || '请求失败') + (d.trace_id ? ' · trace_id: ' + d.trace_id : '') }]
      } else if (evt.event === 'done') {
        msg.completed = true
      }
    }, activeController.signal)
  } catch (err) {
    msg.blocks = [{ type: 'danger', content: `【500】网络异常：${err?.message || '请稍后重试'}` }]
  } finally {
    msg.streaming = false
    if (requestSession === sessionId.value && !disposed) {
      streaming.value = false
      typing.value = false
      activeController = null
      scrollBottom()
    }
  }
}

function clear() {
  activeController?.abort()
  activeController = null
  streaming.value = false
  typing.value = false
  sessionId.value = newSessionId()
  if (!USE_MOCK) sessionStorage.removeItem(storageKey)
  messages.value = []
  input.value = ''
  truncated.value = false
  emit('session-change', sessionId.value)
}

async function restoreHistory() {
  if (USE_MOCK || streaming.value || restoring.value) return
  restoring.value = true
  const currentSession = sessionId.value
  try {
    let res = await api.chatHistory(currentSession, { page: 1, page_size: 100 })
    if (disposed || currentSession !== sessionId.value) return
    if (res.code === 404) { store.notify('当前会话暂无历史记录'); return }
    if (res.code !== 200) { store.notify('【' + res.code + '】' + res.message, 'error'); return }
    const total = res.data?.total || 0
    let rows = Array.isArray(res.data) ? res.data : res.data?.items || []
    // 超过一页时取最近两页，保证可恢复完整的最后 20 轮。
    if (total > 100) {
      const lastPage = Math.ceil(total / 100)
      const pages = await Promise.all([lastPage - 1, lastPage].map((page) => api.chatHistory(currentSession, { page, page_size: 100 })))
      const failed = pages.find((p) => p.code !== 200)
      if (failed) { store.notify('【' + failed.code + '】' + failed.message, 'error'); return }
      rows = pages.flatMap((p) => p.data?.items || [])
    }
    if (disposed || currentSession !== sessionId.value) return
    messages.value = rows.map((r) => ({ id: nextId(), role: r.role, time: r.create_time || '', blocks: [{ type: 'text', content: r.content }] }))
    enforceLimit()
    scrollBottom()
  } finally { restoring.value = false }
}
onMounted(() => { if (savedSession) restoreHistory() })

function onKeydown(e) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}

function copySql(sql) {
  navigator.clipboard?.writeText(sql)
}

function remaining(block) {
  if (!block.expiresAt) return ''
  const ms = Math.max(0, block.expiresAt - nowTs.value)
  return `${Math.floor(ms / 60000)}:${String(Math.floor(ms % 60000 / 1000)).padStart(2, '0')}`
}

function confirmBlock(block, ok) {
  emit(ok ? 'confirm' : 'decline', block)
}

// ---------- 业务操作 Agent 的确认卡片与候选列表 ----------
// params 已由服务端按字段掩码，前端原样展示、不再脱敏（API 2.2）。
const OP_PARAM_LABELS = {
  customer_name: '客户', product_name: '产品', customer_id: '客户编号', product_id: '产品编号',
  amount: '金额（元）', shares: '份额',
  counterparty_name: '收款方户名', counterparty_account: '收款账号', counterparty_region: '收款方地区',
  phone: '新手机号', email: '新邮箱', address: '新地址',
  order_type: '工单类型', priority: '优先级', description: '说明', alert_no: '预警编号',
}
function opParamRows(params) {
  if (!params || typeof params !== 'object') return []
  return Object.entries(params)
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => [OP_PARAM_LABELS[k] || k, typeof v === 'object' ? JSON.stringify(v) : String(v)])
}

function opExpired(block) {
  return block.expiresAt > 0 && block.expiresAt <= nowTs.value
}

// 候选选择（API 2.2 need_disambiguation）：客户选序号、产品选代码，
// 与后端 extract.pick_candidate 的解析口径一致（"第2个" / 完整产品代码）。
function pickCandidate(c) {
  if (c.product_code) send(String(c.product_code))
  else send(`选择第${c.index}个`)
}

// "确认"带 confirm_token 走对话入口（API 第五节）；"取消"作废本地卡片，并发一句"取消"，
// 服务端据此作废本人经办的待确认令牌、清空本流程状态（2026-12-06 补）。卡片已过期时只作废本地卡片。
function opConfirm(block) {
  if (block.acted || opExpired(block) || streaming.value) return
  block.acted = true
  send('确认', { confirmToken: block.token })
}
function opCancel(block) {
  if (block.acted || streaming.value) return
  block.acted = true
  emit('decline', block)
  if (!opExpired(block)) send('取消')
}

// ---------- 风控 Agent 块辅助：级别颜色与文字同时显示（不只靠颜色），金额按字符串原样展示 ----------
const RISK_LEVEL_TAG = { red: 'danger', yellow: 'warning', blue: 'primary' }
const RISK_LEVEL_LABEL = { red: '红', yellow: '黄', blue: '蓝' }
const RISK_ACTION_LABEL = { start: '开始处理', confirm: '确认', dismiss: '排除', report: '模拟报送' }
function riskLevelTag(level) { return RISK_LEVEL_TAG[level] || 'info' }
function riskLevelLabel(level) { return `${RISK_LEVEL_LABEL[level] || level || '—'}色` }
function riskActionLabel(action) { return RISK_ACTION_LABEL[action] || action || '—' }
function fmtRiskTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString('zh-CN', { hour12: false })
}
function openAlertBlock(alert) {
  const id = alert?.alert_id
  if (Number.isInteger(id) && id >= 1) emit('alert-open', id)
}

defineExpose({ pushAssistant, messages, sessionId, clear, restoreHistory, send })
</script>

<template>
  <el-row :gutter="16" class="chat-layout">
    <el-col :xs="24" :lg="17">
    <el-card class="chat-card">
      <template #header><div class="chat-head">
        <div class="chat-agent">
          <div class="chat-agent-icon" :style="{ background: color }">
            <component :is="icon" :size="19" />
          </div>
          <div>
            <div class="chat-agent-name">{{ agentName }}</div>
            <div class="chat-agent-status"><el-badge is-dot type="success" class="status-dot"><span class="status-dot-anchor"></span></el-badge> {{ streaming ? 'SSE 流式输出中…' : '在线' }} · {{ agentSubtitle || (USE_MOCK ? 'Mock 推理服务已就绪' : '客服服务已连接') }}</div>
          </div>
        </div>
        <div class="row" style="gap:8px">
          <el-tag size="small" type="info" effect="plain" :title="sessionId" class="mono">会话 {{ sessionId.slice(-8) }}</el-tag>
          <el-button v-if="!USE_MOCK" size="small" :loading="restoring" :disabled="streaming" @click="restoreHistory">{{ restoring ? '恢复中…' : '恢复历史' }}</el-button>
          <el-button size="small" :disabled="restoring" @click="clear"><RotateCcw :size="13" style="margin-right:3px" />新会话</el-button>
        </div>
      </div></template>

      <div ref="bodyEl" class="chat-body">
        <p class="chat-date">{{ USE_MOCK ? '今天 · 演示会话（所有回答均为 Mock 数据，归档前已脱敏）' : '当前会话 · 回复及知识来源均由服务端返回' }}</p>
        <div v-if="truncated" class="tiny muted mb-12">已超过 20 轮上下文窗口，最早轮次已截掉（FR-808）。</div>

        <div v-for="msg in messages" :key="msg.id" class="msg" :class="msg.role">
          <el-avatar :size="30" shape="square" class="msg-avatar" :style="{ background: msg.role === 'user' ? '#94a3b8' : color }">
            {{ msg.role === 'user' ? '我' : 'AI' }}
          </el-avatar>
          <div class="msg-content">
            <template v-for="(block, index) in msg.blocks" :key="index">
              <div v-if="block.type === 'text'" class="bubble">{{ block.content }}</div>

              <el-alert
                v-else-if="block.type === 'notice'"
                class="mt-8 chat-alert"
                :type="block.tone === 'red' ? 'error' : block.tone === 'gold' ? 'warning' : 'info'"
                :title="block.content"
                :closable="false"
                show-icon
              />

              <div v-else-if="block.type === 'list'" class="msg-block">
                <div class="bubble" style="padding-bottom:6px">
                  <div v-if="block.title" class="strong" style="margin-bottom:6px">{{ block.title }}</div>
                  <div v-for="(item, i) in block.items" :key="i" style="display:flex;gap:8px;padding:3px 0;font-size:12.5px">
                    <CheckCircle2 :size="14" color="#16a34a" style="flex:0 0 14px;margin-top:3px" />
                    <span>{{ item }}</span>
                  </div>
                </div>
              </div>

              <el-card shadow="never" v-else-if="block.type === 'sources'" class="msg-block" style="border-left:3px solid #c9a84c;background:#fffdf7">
                <template #header><div class="row small strong" style="color:#8a6b1f">
                  <FileText :size="14" /> 引用来源 · 共 {{ block.items.length }} 条
                </div></template>
                <div v-for="(s, i) in block.items" :key="i" class="source-row">
                  <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">【{{ i + 1 }}】{{ s.name }}</span>
                  <span class="muted tiny" style="width:52px;text-align:right">{{ Number(s.score).toFixed(2) }}</span>
                  <el-progress :percentage="Math.max(0, Math.min(100, Number(s.score) * 100))" :stroke-width="4" :show-text="false" color="#c9a84c" style="width:52px" />
                </div>
              </el-card>

              <div v-else-if="block.type === 'products'" class="msg-block">
                <el-alert v-if="block.note" class="mb-12" type="warning" :title="block.note" :closable="false" />
                <el-card shadow="never" v-for="(p, i) in block.items" :key="i" class="mb-12">
                  <div class="row between wrap">
                    <span class="strong small">{{ i + 1 }}. {{ p.name }}</span>
                    <el-tag size="small" :type="p.risk === 'R1' ? 'success' : p.risk === 'R2' ? 'primary' : p.risk === 'R3' ? 'warning' : 'danger'">{{ p.risk }}</el-tag>
                  </div>
                  <div class="row wrap tiny muted mt-8">
                    <span>预期年化 <b style="color:#16a34a">{{ p.return }}</b></span>
                    <span>起投 {{ p.min }}</span>
                    <span>匹配度 {{ p.match }}</span>
                  </div>
                  <div class="small mt-8">{{ p.reason }}</div>
                </el-card>
              </div>

              <div v-else-if="block.type === 'sql'" class="msg-block">
                <div class="code-block">
                  <div class="code-head"><span>实际执行的 SQL · 已通过服务端只读校验与行范围改写{{ block.injectedTables ? ` · 注入 ${block.injectedTables} 张表 · ${block.fewShots ?? 3} 个 few-shot` : '' }}</span><el-button size="small" text style="color:#dcc071" @click="copySql(block.sql)"><Copy :size="12" style="margin-right:2px" />复制</el-button></div>
                  {{ block.sql }}
                </div>
                <el-card v-if="block.chartable" class="mt-8" :body-style="{ padding: '8px 8px 2px' }" style="overflow:hidden">
                  <div class="row between wrap" style="padding:2px 4px 6px">
                    <span class="small strong">结果图表{{ block.chartable.series.length > 1 ? '（饼图取第一列数值）' : '' }}</span>
                    <el-radio-group v-model="block.chartType" size="small">
                      <el-radio-button value="bar">柱状图</el-radio-button>
                      <el-radio-button value="pie">饼图</el-radio-button>
                    </el-radio-group>
                  </div>
                  <EChart :height="260" :option="block.chartType === 'pie' ? sqlPieOption(block.chartable) : sqlBarOption(block.chartable)" />
                </el-card>
                <el-card class="mt-8" :body-style="{ padding: '0' }" style="overflow:hidden">
                  <el-table :data="block.rows.map((row) => Object.fromEntries(row.map((cell, ci) => ['c' + ci, cell])))" size="small" style="width:100%">
                    <el-table-column v-for="(c, ci) in block.columns" :key="c" :prop="'c' + ci" :label="c" :align="ci > 0 ? 'right' : 'left'" />
                  </el-table>
                </el-card>
                <el-alert v-if="block.tableNote" class="mt-8" type="warning" :title="block.tableNote" :closable="false" show-icon />
                <el-alert v-if="block.limited" class="mt-8" type="warning" title="结果超过 100 行，只显示前 100 行" :closable="false" show-icon />
                <el-alert v-if="block.interpretation" class="mt-8" type="info" :closable="false" show-icon>
                  <template #title><span><b>结果解读：</b>{{ block.interpretation }}</span></template>
                </el-alert>
                <div class="muted tiny mt-8">
                  返回 {{ block.rowCount ?? block.rows.length }} 行{{ block.limited ? '（已截断至前 100 行）' : '' }}{{ block.llmRows != null ? ` · 传给 LLM ${block.llmRows} 行` : '' }}{{ block.time ? ` · 执行耗时 ${block.time}` : '' }}{{ block.cacheHit != null ? ` · 命中缓存：${block.cacheHit ? '是' : '否'}` : '' }}{{ block.dataTime ? ` · 数据时点 ${block.dataTime}` : '' }}
                </div>
              </div>

              <div v-else-if="block.type === 'steps'" class="msg-block">
                <div class="bubble">
                  <div v-for="(s, i) in block.items" :key="i" class="row" style="padding:5px 0;font-size:12.5px;align-items:flex-start">
                    <CheckCircle2 :size="15" color="#16a34a" style="flex:0 0 15px;margin-top:2px" />
                    <div><b>{{ s.label }}</b><div class="muted tiny" style="margin-top:2px">{{ s.detail }}</div></div>
                  </div>
                </div>
              </div>

              <el-alert
                v-else-if="block.type === 'danger'"
                class="msg-block"
                type="error"
                :title="block.content"
                :closable="false"
                show-icon
              />

              <el-card v-else-if="block.type === 'confirm'" class="msg-block" style="border-color:#f3e6bd;background:#fffdf7">
                <template #header><div class="row between wrap">
                  <span class="row small strong"><ShieldAlert :size="15" color="#e08a0b" /> 待二次确认</span>
                  <el-tag size="small" type="warning">绑定经办人 · 剩余 {{ remaining(block) }}</el-tag>
                </div></template>
                <div >
                  <el-descriptions :column="1" border size="small"><el-descriptions-item v-for="(row, i) in block.rows" :key="i"><template #label>{{ row[0] }}</template>{{ row[1] }}</el-descriptions-item></el-descriptions>
                  <div class="muted tiny mt-12">{{ block.tip || '请在弹窗中点击“确认执行”；超时、换人或参数变更均视为未确认，需重新发起。' }}</div>
                  <div class="row mt-12" style="gap:8px">
                    <el-button size="small" color="#c9a84c" @click="confirmBlock(block, true)">确认执行</el-button>
                    <el-button size="small" @click="confirmBlock(block, false)">取消</el-button>
                  </div>
                </div>
              </el-card>

              <el-card v-else-if="block.type === 'result'" class="msg-block" >
                <div class="row" style="align-items:flex-start">
                  <CheckCircle2 :size="17" color="#16a34a" style="flex:0 0 17px;margin-top:2px" />
                  <div>
                    <div class="strong" style="color:#166534">{{ block.title }}</div>
                    <el-descriptions :column="1" border size="small"><el-descriptions-item v-for="(row, i) in block.rows" :key="i"><template #label>{{ row[0] }}</template>{{ row[1] }}</el-descriptions-item></el-descriptions>
                  </div>
                </div>
              </el-card>

              <el-card v-else-if="block.type === 'alert'" class="msg-block" style="border-left:3px solid #dc2626">
                <div class="row small"><ShieldAlert :size="15" color="#dc2626" /><b>{{ block.title }}</b><el-tag size="small" type="danger">{{ block.level }}</el-tag></div>
                <div class="muted small mt-8">{{ block.detail }}</div>
              </el-card>

              <div v-else-if="block.type === 'compare'" class="msg-block">
                <div class="bubble">
                  <div class="strong mb-12">{{ block.title }}</div>
                  <div v-for="(row, i) in block.rows" :key="i" class="row small" style="justify-content:space-between;padding:7px 0;border-bottom:1px dashed var(--border)">
                    <span>{{ row[0] }}</span><span class="strong" :style="{ color: row[2] }">{{ row[1] }}</span>
                  </div>
                </div>
              </div>

              <el-card v-else-if="block.type === 'recommend'" shadow="never" class="msg-block" style="border-left:3px solid #16a34a">
                <template #header>
                  <div class="row between wrap">
                    <span class="row small strong" style="color:#166534">产品推荐 · 适当性过滤后 {{ block.items.length }} 款</span>
                    <el-tag v-if="block.ruleVersion" size="small" type="info" effect="plain">规则 {{ block.ruleVersion }}</el-tag>
                  </div>
                </template>
                <el-alert v-if="block.riskAlertNotice" class="mb-12" type="warning" :title="block.riskAlertNotice" :closable="false" show-icon />
                <el-alert v-if="block.reasonCode" class="mb-12" type="error" :closable="false" show-icon>
                  <template #title><span style="font-size:12px">未生成推荐，原因码：{{ block.reasonCode }}</span></template>
                </el-alert>
                <el-table v-if="block.items.length" :data="block.items" size="small" style="width:100%">
                  <el-table-column type="expand">
                    <template #default="{ row }">
                      <div style="padding:6px 12px">
                        <div v-for="(r, ri) in row.reasons || []" :key="ri" class="tiny" style="padding:3px 0;color:var(--text-secondary)">
                          · {{ r.text }}<span v-if="r.profile_field" class="muted">（画像字段 {{ r.profile_field }}：{{ r.value }}）</span>
                        </div>
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column prop="product_name" label="产品名称" min-width="180" />
                  <el-table-column prop="product_type" label="类型" width="110" />
                  <el-table-column label="风险" width="70" align="center">
                    <template #default="{ row }">
                      <el-tag size="small" :type="row.risk_level === 'R1' ? 'success' : row.risk_level === 'R2' ? 'primary' : row.risk_level === 'R3' ? 'warning' : 'danger'">{{ row.risk_level }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="expected_return" label="预期年化%" width="100" align="right">
                    <template #default="{ row }">{{ row.expected_return || '—' }}</template>
                  </el-table-column>
                  <el-table-column prop="score" label="评分" width="80" align="right" />
                </el-table>
                <el-collapse v-if="block.reasoning" class="mt-12">
                  <el-collapse-item name="reasoning">
                    <template #title><span class="small">推荐理由说明（服务端生成）</span></template>
                    <div class="tiny" style="white-space:pre-wrap;color:var(--text-secondary)">{{ block.reasoning }}</div>
                  </el-collapse-item>
                </el-collapse>
              </el-card>

              <el-card v-else-if="block.type === 'holdings'" shadow="never" class="msg-block">
                <template #header>
                  <div class="row small strong">持仓明细（后端返回，金额按字符串原样展示）</div>
                </template>
                <template v-if="block.items.length">
                  <el-table :data="block.items" size="small" style="width:100%">
                    <el-table-column prop="product_name" label="产品" min-width="150" show-overflow-tooltip />
                    <el-table-column label="类型" width="96">
                      <template #default="{ row }">{{ row.product_type || '—' }}</template>
                    </el-table-column>
                    <el-table-column label="风险" width="64" align="center">
                      <template #default="{ row }">
                        <el-tag v-if="row.risk_level" size="small" :type="row.risk_level === 'R1' ? 'success' : row.risk_level === 'R2' ? 'primary' : row.risk_level === 'R3' ? 'warning' : 'danger'">{{ row.risk_level }}</el-tag>
                        <span v-else>—</span>
                      </template>
                    </el-table-column>
                    <el-table-column label="份额" width="122" align="right">
                      <template #default="{ row }">{{ row.shares ?? '—' }}</template>
                    </el-table-column>
                    <el-table-column label="成本（元）" width="116" align="right">
                      <template #default="{ row }">{{ row.cost_amount ?? '—' }}</template>
                    </el-table-column>
                    <el-table-column prop="current_value" label="市值（元）" width="116" align="right" />
                    <el-table-column label="盈亏（元）" width="112" align="right">
                      <template #default="{ row }">
                        <span :style="{ color: num(row.profit_loss) > 0 ? '#16a34a' : num(row.profit_loss) < 0 ? '#dc2626' : 'inherit' }">{{ row.profit_loss ?? '—' }}</span>
                      </template>
                    </el-table-column>
                  </el-table>
                  <div class="mt-8" style="min-width:0">
                    <div class="small strong" style="margin-bottom:2px">市值占比</div>
                    <EChart :height="230" :option="donutOption(block.items, 'product_name', 'current_value')" />
                  </div>
                </template>
                <el-empty v-else description="暂无持仓" :image-size="48" />
                <template v-if="block.industries.length">
                  <div class="small strong mt-12" style="margin-bottom:2px">行业分布（市值乘行业权重）</div>
                  <EChart :height="230" :option="piePercentOption(block.industries, 'industry', 'ratio')" />
                </template>
                <div v-if="block.markets.length" class="mt-12 row wrap tiny">
                  <span class="muted">持仓穿透市场：</span>
                  <el-tag v-for="m in block.markets" :key="m" size="small" type="info" effect="plain" style="margin-right:6px">{{ m }}</el-tag>
                </div>
              </el-card>

              <el-card v-else-if="block.type === 'transactions'" shadow="never" class="msg-block">
                <template #header>
                  <div class="row small strong">交易进度（后端返回，金额按字符串原样展示）</div>
                </template>
                <el-table :data="block.items" size="small" style="width:100%">
                  <el-table-column prop="transaction_no" label="流水号" min-width="140" show-overflow-tooltip>
                    <template #default="{ row }"><span class="mono tiny">{{ row.transaction_no || '—' }}</span></template>
                  </el-table-column>
                  <el-table-column label="类型" width="76" align="center">
                    <template #default="{ row }">{{ row.transaction_type || '—' }}</template>
                  </el-table-column>
                  <el-table-column label="产品" min-width="130" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.product_name || '—' }}</template>
                  </el-table-column>
                  <el-table-column label="金额（元）/ 份额" width="126" align="right">
                    <template #default="{ row }">{{ row.amount ?? row.shares ?? '—' }}</template>
                  </el-table-column>
                  <el-table-column label="状态" width="82" align="center">
                    <template #default="{ row }">
                      <el-tag size="small" :type="row.status === '待确认' ? 'warning' : row.status === '已确认' ? 'success' : row.status === '失败' ? 'danger' : 'info'" effect="light">{{ row.status || '—' }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="交易时间" width="150" align="right">
                    <template #default="{ row }"><span class="tiny">{{ row.trade_time || '—' }}</span></template>
                  </el-table-column>
                  <el-table-column label="确认日" width="96" align="right">
                    <template #default="{ row }"><span class="tiny">{{ row.confirm_date || '—' }}</span></template>
                  </el-table-column>
                </el-table>
              </el-card>

              <el-card v-else-if="block.type === 'allocation'" shadow="never" class="msg-block">
                <template #header>
                  <div class="row between wrap">
                    <span class="row small strong">建议资产配置比例</span>
                    <el-tag size="small" type="primary" effect="plain">风险等级 {{ block.riskLevelCode }}</el-tag>
                  </div>
                </template>
                <el-table :data="Object.entries(block.ratios || {}).map(([cls, pct]) => ({ cls, pct }))" size="small" style="width:100%">
                  <el-table-column prop="cls" label="资产类别" min-width="120" />
                  <el-table-column label="建议比例" width="120" align="right">
                    <template #default="{ row }">{{ row.pct }}%</template>
                  </el-table-column>
                </el-table>
              </el-card>

              <el-card v-else-if="block.type === 'compareInfo'" shadow="never" class="msg-block" style="border-left:3px solid #7c3aed">
                <template #header>
                  <div class="row small strong" style="color:#6b21a8">对比分析 · 图谱事实 {{ block.graphFacts }} 条 / 向量命中 {{ block.vectorHits }} 条</div>
                </template>
                <el-descriptions :column="1" border size="small">
                  <el-descriptions-item v-if="block.entities.customers?.length"><template #label>涉及客户</template>{{ block.entities.customers.join('、') }}</el-descriptions-item>
                  <el-descriptions-item v-if="block.entities.products?.length"><template #label>涉及产品</template>{{ block.entities.products.join('、') }}</el-descriptions-item>
                  <el-descriptions-item v-if="block.entities.industries?.length"><template #label>涉及行业</template>{{ block.entities.industries.join('、') }}</el-descriptions-item>
                  <el-descriptions-item v-if="block.entities.managers?.length"><template #label>基金经理</template>{{ block.entities.managers.join('、') }}</el-descriptions-item>
                </el-descriptions>
                <template v-if="block.commonHoldings.length">
                  <div class="small strong mt-12" style="margin-bottom:6px">共同持仓</div>
                  <el-table :data="block.commonHoldings" size="small" style="width:100%">
                    <el-table-column v-for="col in Object.keys(block.commonHoldings[0] || {})" :key="col" :prop="col" :label="col" min-width="110">
                      <template #default="{ row }">{{ typeof row[col] === 'object' && row[col] !== null ? JSON.stringify(row[col]) : (row[col] ?? '—') }}</template>
                    </el-table-column>
                  </el-table>
                </template>
              </el-card>

              <!-- 业务操作 Agent：同名客户 / 模糊产品的可点选候选（API 2.2 need_disambiguation） -->
              <el-card v-else-if="block.type === 'opCandidates'" shadow="never" class="msg-block" style="border-left:3px solid #e08a0b">
                <template #header>
                  <div class="row small strong" style="color:#92650a">请选择候选项 · 点击后直接发送</div>
                </template>
                <div v-for="(c, i) in block.items" :key="i" class="row between wrap" style="padding:6px 0;border-bottom:1px dashed var(--border)">
                  <span class="small">
                    {{ c.index }}. <b>{{ c.name || c.product_name }}</b>
                    <span class="muted tiny" v-if="c.phone_tail"> · 手机尾号 {{ c.phone_tail }}</span>
                    <span class="muted tiny mono" v-if="c.product_code"> · {{ c.product_code }}</span>
                    <el-tag v-if="c.risk_level" size="small" effect="plain" style="margin-left:6px">{{ c.risk_level }}</el-tag>
                  </span>
                  <el-button size="small" color="#c9a84c" plain :disabled="streaming" @click="pickCandidate(c)">选它</el-button>
                </div>
              </el-card>

              <!-- 业务操作 Agent：二次确认卡片（API 2.2 pending_confirm / 第五节） -->
              <el-card v-else-if="block.type === 'opConfirm'" class="msg-block" style="border-color:#f3e6bd;background:#fffdf7">
                <template #header><div class="row between wrap">
                  <span class="row small strong"><ShieldAlert :size="15" color="#e08a0b" /> 待二次确认</span>
                  <el-tag v-if="!block.acted && !opExpired(block)" size="small" type="warning">到期 {{ new Date(block.expiresAt).toLocaleTimeString('zh-CN', { hour12: false }) }} · 剩余 {{ remaining(block) }}</el-tag>
                  <el-tag v-else-if="opExpired(block)" size="small" type="info">已过期</el-tag>
                  <el-tag v-else size="small" type="info">已处理</el-tag>
                </div></template>
                <div>
                  <div class="small" style="margin-bottom:8px">{{ block.summary }}</div>
                  <el-descriptions v-if="block.params.length" :column="1" border size="small">
                    <el-descriptions-item v-for="(row, i) in block.params" :key="i"><template #label>{{ row[0] }}</template>{{ row[1] }}</el-descriptions-item>
                  </el-descriptions>
                  <div class="muted tiny mt-12">超时、换人或同会话发起新操作均视为未确认；确认后才生成流水与工单。</div>
                  <div class="row mt-12" style="gap:8px">
                    <el-button size="small" color="#c9a84c" :disabled="block.acted || opExpired(block) || streaming" @click="opConfirm(block)">确认</el-button>
                    <el-button size="small" :disabled="block.acted || streaming" @click="opCancel(block)">取消</el-button>
                  </div>
                </div>
              </el-card>

              <!-- 业务操作 Agent：受理结果卡片（API 2.2 accepted） -->
              <el-card v-else-if="block.type === 'opResult'" class="msg-block">
                <div class="row" style="align-items:flex-start">
                  <CheckCircle2 :size="17" color="#16a34a" style="flex:0 0 17px;margin-top:2px" />
                  <div style="flex:1">
                    <div class="strong" style="color:#166534">操作已受理</div>
                    <el-descriptions :column="1" border size="small">
                      <el-descriptions-item v-if="block.transactionNo"><template #label>流水号</template><span class="mono">{{ block.transactionNo }}</span></el-descriptions-item>
                      <el-descriptions-item v-if="block.transactionStatus"><template #label>交易状态</template>{{ block.transactionStatus }}</el-descriptions-item>
                      <el-descriptions-item v-if="block.confirmDate"><template #label>确认日</template>{{ block.confirmDate }}</el-descriptions-item>
                      <el-descriptions-item v-if="block.workOrderNo"><template #label>工单号</template><span class="mono">{{ block.workOrderNo }}</span></el-descriptions-item>
                      <el-descriptions-item v-for="(row, i) in block.params" :key="i"><template #label>{{ row[0] }}</template>{{ row[1] }}</el-descriptions-item>
                    </el-descriptions>
                  </div>
                </div>
              </el-card>

              <!-- 业务操作 Agent：拒绝块（API 2.2 rejected），正文已在气泡里，这里补原因码 -->
              <el-alert
                v-else-if="block.type === 'opRejected'"
                class="msg-block"
                type="error"
                :closable="false"
                show-icon
              >
                <template #title>
                  <span style="font-size:12.5px">操作被拒绝{{ block.code ? ` · code ${block.code}` : '' }}<template v-if="block.code === 1005">（适当性不匹配）</template><template v-else-if="block.code === 403">（无权限）</template></span>
                </template>
                <span style="font-size:12px">{{ block.reason }}</span>
              </el-alert>

              <!-- 风控 Agent：预警列表（数组）渲染表格，行可点开详情；详情（对象）渲染描述列表（API 2.8/D7） -->
              <el-card v-else-if="block.type === 'riskAlerts'" shadow="never" class="msg-block" style="border-left:3px solid #dc2626">
                <template #header>
                  <div class="row small strong" style="color:#991b1b">待核查线索 · 结构化结果（编号掩码以此为准）</div>
                </template>
                <el-table v-if="block.items.length" :data="block.items" size="small" style="width:100%" :row-style="{ cursor: 'pointer' }" @row-click="openAlertBlock">
                  <el-table-column label="编号" min-width="160">
                    <template #default="{ row }"><span class="mono tiny">{{ row.alert_no }}</span></template>
                  </el-table-column>
                  <el-table-column label="客户" width="90">
                    <template #default="{ row }">{{ row.customer?.customer_name || '—' }}</template>
                  </el-table-column>
                  <el-table-column label="级别" width="72" align="center">
                    <template #default="{ row }"><el-tag size="small" :type="riskLevelTag(row.alert_level)">{{ riskLevelLabel(row.alert_level) }}</el-tag></template>
                  </el-table-column>
                  <el-table-column label="状态" width="86" align="center">
                    <template #default="{ row }"><el-tag size="small" :type="row.status === '未处理' ? 'danger' : row.status === '处理中' ? 'warning' : row.status === '已确认' ? 'success' : 'info'">{{ row.status }}</el-tag></template>
                  </el-table-column>
                  <el-table-column label="时间" width="140" align="right">
                    <template #default="{ row }"><span class="tiny">{{ fmtRiskTime(row.create_time) }}</span></template>
                  </el-table-column>
                  <el-table-column width="72">
                    <template #default="{ row }"><el-button size="small" text type="primary" @click.stop="openAlertBlock(row)">详情</el-button></template>
                  </el-table-column>
                </el-table>
                <el-descriptions v-else-if="block.detail" :column="1" border size="small">
                  <el-descriptions-item label="编号"><span class="mono tiny">{{ block.detail.alert_no }}</span></el-descriptions-item>
                  <el-descriptions-item label="客户">{{ block.detail.customer?.customer_name || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="类型">{{ block.detail.alert_type || '—' }} · {{ block.detail.alert_source || '规则命中' }}</el-descriptions-item>
                  <el-descriptions-item label="级别">
                    <el-tag size="small" :type="riskLevelTag(block.detail.alert_level)">{{ riskLevelLabel(block.detail.alert_level) }}</el-tag>
                    <span class="tiny muted" style="margin-left:8px">置信度 {{ block.detail.confidence != null ? Number(block.detail.confidence).toFixed(2) : '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item v-if="block.detail.rule_ids?.length" label="命中规则"><span class="mono tiny">{{ block.detail.rule_ids.join('、') }}</span></el-descriptions-item>
                  <el-descriptions-item label="状态">{{ block.detail.status }} · {{ block.detail.report_status || '未上报' }}</el-descriptions-item>
                  <el-descriptions-item v-if="block.detail.trigger_detail?.hits?.length" label="触发明细">
                    <div v-for="h in block.detail.trigger_detail.hits" :key="h.rule_id" class="tiny" style="padding:2px 0">· <b class="mono">{{ h.rule_id }}</b> {{ h.rule_name }}：{{ h.detail }}</div>
                  </el-descriptions-item>
                  <el-descriptions-item label="时间">{{ fmtRiskTime(block.detail.create_time) }} · 规则版本 {{ block.detail.rule_version || '—' }}</el-descriptions-item>
                  <el-descriptions-item v-if="block.detail.work_order" label="关联工单"><span class="mono tiny">{{ block.detail.work_order.work_order_no }}</span> · {{ block.detail.work_order.status }}</el-descriptions-item>
                  <el-descriptions-item v-if="block.detail.handle_result" label="处置结论"><span style="white-space:pre-wrap">{{ block.detail.handle_result }}</span></el-descriptions-item>
                </el-descriptions>
                <el-button v-if="block.detail?.alert_id" size="small" type="danger" plain style="margin-top:8px" @click="openAlertBlock(block.detail)">在风控页打开</el-button>
              </el-card>

              <!-- 风控 Agent：处置结果卡片（handled；报送一律注明模拟，OQ-17） -->
              <el-card v-else-if="block.type === 'riskHandled'" shadow="never" class="msg-block">
                <div class="row" style="align-items:flex-start">
                  <CheckCircle2 :size="17" color="#16a34a" style="flex:0 0 17px;margin-top:2px" />
                  <div style="flex:1">
                    <div class="strong" style="color:#166534">处置完成 · {{ riskActionLabel(block.result.action) }}</div>
                    <el-descriptions :column="1" border size="small">
                      <el-descriptions-item label="预警编号"><span class="mono tiny">{{ block.result.alert_no }}</span></el-descriptions-item>
                      <el-descriptions-item label="状态">{{ block.result.status || '—' }}</el-descriptions-item>
                      <el-descriptions-item label="报送状态">
                        {{ block.result.report_status || '未上报' }}<span v-if="block.result.report_status === '模拟报送'" class="tiny muted">（仅记录状态，未对接真实监管渠道）</span>
                      </el-descriptions-item>
                      <el-descriptions-item v-if="block.result.handle_result" label="处置结论"><span style="white-space:pre-wrap">{{ block.result.handle_result }}</span></el-descriptions-item>
                      <el-descriptions-item v-if="block.result.handle_time" label="处置时间">{{ fmtRiskTime(block.result.handle_time) }}</el-descriptions-item>
                      <el-descriptions-item v-if="block.result.work_order_no" label="关联工单"><span class="mono tiny">{{ block.result.work_order_no }}</span> · {{ block.result.work_order_status }}</el-descriptions-item>
                    </el-descriptions>
                  </div>
                </div>
              </el-card>
            </template>
            <div class="msg-time">{{ msg.time }}<span v-if="msg.streamed"> · SSE 流式输出 {{ msg.streaming ? '…' : (msg.completed ? '· [DONE]' : '· 已中断') }}</span></div>
          </div>
        </div>

        <div v-if="typing" class="msg assistant">
          <el-avatar :size="30" shape="square" class="msg-avatar" :style="{ background: color }">AI</el-avatar>
          <div class="bubble typing"><span></span><span></span><span></span></div>
        </div>
      </div>

      <div class="chat-input">
        <div class="quick-prompts">
          <el-button
            v-for="s in suggestions"
            :key="s"
            size="small"
            round
            plain
            color="#c9a84c"
            @click="send(s)"
          >{{ s }}</el-button>
        </div>
        <div class="input-row">
          <el-input
            v-model="input"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 4 }"
            :placeholder="placeholder"
            :disabled="streaming || restoring"
            maxlength="2000"
            resize="none"
            @keydown="onKeydown"
          />
          <el-button
            type="primary"
            size="large"
            :loading="streaming"
            :disabled="!input.trim() || typing || streaming || restoring"
            @click="send()"
          ><Send v-if="!streaming" :size="14" style="margin-right:4px" />{{ streaming ? '回复中' : '发送' }}</el-button>
        </div>
      </div>
    </el-card>
    </el-col>

    <el-col :xs="24" :lg="7"><el-space direction="vertical" fill style="width:100%" :size="16">
      <slot name="context" />
    </el-space></el-col>
  </el-row>
</template>
