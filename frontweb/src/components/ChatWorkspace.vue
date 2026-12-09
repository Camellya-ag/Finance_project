<script setup>
import { ref, nextTick, defineProps, defineExpose, defineEmits, computed, onUnmounted, onMounted, useSlots } from 'vue'
import {
  FileText, Send, Square, ShieldAlert, CheckCircle2, Copy, Bot,
  PanelLeftClose, PanelLeftOpen, Timer, Workflow, AlertTriangle, Tag, MessageCircleQuestion,
  ChevronRight, ListTree, TrendingUp, ArrowLeftRight, BarChart3, ShieldCheck, BookOpenText,
  Wallet, PieChart, Scale, UserRound, FileWarning, ClipboardList, Sparkles, Database, Search,
  Inbox, Contact, Users, Package, Brain, GraduationCap,
} from 'lucide-vue-next'
import { ElMessage } from 'element-plus'
import api from '../api/index.js'
import { store } from '../store.js'
import EChart from './EChart.vue'
import SessionSidebar from './chat/SessionSidebar.vue'
import TraceDrawer from './chat/TraceDrawer.vue'
import { renderMarkdown, isMarkdownCopyTarget, markdownCopyText } from '../utils/markdown.js'
import { showStandaloneTypingRow, showTypingInMessage } from '../utils/chat.js'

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

// ---------- Markdown 正文块：流式时节流渲染，避免每个 delta 重排（OQ-42 ③） ----------
function makeTextBlock(content) {
  const block = { type: 'text', content: String(content ?? ''), html: '' }
  renderBlockNow(block)
  return block
}
function renderBlockNow(block) {
  block.html = renderMarkdown(block.content)
}
const pendingRender = new Map()
function renderBlockThrottled(block) {
  if (!block.html && block.content) { renderBlockNow(block); return }
  if (pendingRender.has(block)) return
  const timer = setTimeout(() => {
    pendingRender.delete(block)
    renderBlockNow(block)
  }, 120)
  pendingRender.set(block, timer)
}

const props = defineProps({
  agentName: { type: String, required: true },
  agentSubtitle: { type: String, default: '' },
  icon: { type: [Object, Function], default: Bot },
  color: { type: String, default: '#2f6bff' },
  initialMessages: { type: Array, default: () => [] },
  suggestions: { type: Array, default: () => [] },
  // 台账2-2：常见问题分组 [{ title, tone?, questions: [] }]，tone='danger' 是越权/越界测试类。
  // 未传时退化为单一"常见问题"分组（仍走同一个悬浮按钮 + 弹框交互）。
  questionGroups: { type: Array, default: null },
  // 空会话的欢迎语（OQ-42：空会话显示 Agent 图标、欢迎语和示例问题）
  welcome: { type: String, default: '' },
  // 页面只声明 Agent 类型，业务判断全部由后端完成
  agentType: { type: String, default: 'customer' },
  // 兼容旧页面：仍在传 responder 时忽略它，避免模板报警告
  responder: { type: Function, default: null },
  placeholder: { type: String, default: '输入问题，按 Enter 发送…' },
  // 员工代客户咨询：真实模式下传 customer_id（投顾等场景），不传给本人提问
  customerId: { type: [Number, String], default: null },
})
const emit = defineEmits(['confirm', 'decline', 'session-change', 'final-data', 'stream-error', 'alert-open'])
const slots = useSlots()
const hasContext = computed(() => Boolean(slots.context))

const MAX_ROUNDS = 20
function newSessionId() { return crypto.randomUUID() }
const storageKey = 'jr_chat_live_' + (store.user?.id || store.user?.username) + '_' + props.agentType
const savedSession = sessionStorage.getItem(storageKey)
const sessionId = ref(savedSession || newSessionId())
const messages = ref(structuredClone(props.initialMessages))
// 初始消息的正文块补 html（props 传进来的是纯 content）
for (const msg of messages.value) {
  for (const block of msg.blocks || []) {
    if (block?.type === 'text' && block.html == null) renderBlockNow(block)
  }
}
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

// ---------- 布局：会话侧栏与右侧 context 列的响应式（OQ-42：窄屏侧栏收起为抽屉） ----------
const viewportWidth = ref(window.innerWidth)
function onResize() { viewportWidth.value = window.innerWidth }
window.addEventListener('resize', onResize)
// 断点口径：1280 以下侧栏收为抽屉（<768px 一定抽屉）；1400 以下右侧 context 列堆到对话下面，
// 1440 演示宽度下三栏并存：侧栏 260 + 对话 ~680 + context 340
const sidebarAsDrawer = computed(() => viewportWidth.value < 1280)
const contextSideBySide = computed(() => viewportWidth.value >= 1400)
const sidebarInlineVisible = ref(true)
const sidebarDrawerVisible = ref(false)
function toggleSidebar() {
  if (sidebarAsDrawer.value) sidebarDrawerVisible.value = !sidebarDrawerVisible.value
  else sidebarInlineVisible.value = !sidebarInlineVisible.value
}
const sidebarRef = ref(null)

// ---------- 链路抽屉 ----------
const traceVisible = ref(false)
const traceId = ref('')
function openTrace(id) {
  if (!id) return
  traceId.value = id
  traceVisible.value = true
}

onUnmounted(() => {
  disposed = true
  clearInterval(timer)
  window.removeEventListener('resize', onResize)
  activeController?.abort()
})

const now = () => new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
// 历史消息的 create_time 是 ISO 字符串，统一格式化为 HH:mm（当天）或 MM-dd HH:mm（跨天）
function fmtHistoryTime(raw) {
  if (!raw) return ''
  const d = new Date(raw)
  if (isNaN(d.getTime())) return String(raw).slice(0, 16)
  const hm = d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  const today = new Date()
  const sameDay = d.toDateString() === today.toDateString()
  if (sameDay) return hm
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${hm}`
}
let seq = 100
const nextId = () => `m${++seq}`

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
  for (const block of blocks || []) {
    if (block?.type === 'text' && block.html == null) renderBlockNow(block)
  }
  messages.value.push({ id: nextId(), role: 'assistant', time: time || now(), blocks })
  scrollBottom()
}

// 把 final 事件/历史归档的结构化数据还原成块列表。live 流式与刷新后的历史恢复共用同一份构造逻辑；
// restored=true 时二次确认卡片视为已失效（一次性令牌不落库，卡片只读展示）。
function buildPayloadBlocks(d, fullText, { restored = false } = {}) {
  const blocks = fullText ? [makeTextBlock(fullText)] : []
  const sources = d.fallback ? [] : (d.source_references || d.sources || [])
  // 台账2-3：引用来源默认展开，命中分数为空（历史数据）时显示 — 而不是 0.00
  if (sources.length) blocks.push({ type: 'sources', openNames: ['sources'], items: sources.map((r) => ({ ...r, name: r.title && r.source ? `${r.title} · ${r.source}` : (r.title || r.source || '知识来源') })) })
  // 数据分析 Agent：实际执行的 SQL 与查询结果，解读已在正文里
  if (d.sql || d.query_result) {
    const columns = d.query_result?.columns || []
    const rows = d.query_result?.rows || []
    const chartable = sqlChartable(columns, rows)
    blocks.push({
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
    blocks.push({ type: 'transactions', items: d.transactions })
  }
  // 客服 Agent：可购产品清单，服务端已按风评等级过滤并标记已持有
  if (Array.isArray(d.purchasable) && d.purchasable.length) {
    blocks.push({ type: 'purchasable', items: d.purchasable })
  }
  // 投顾 Agent 专有字段（FR-405/FR-803）：结构化结果全部由服务端算好，页面只展示
  if (Array.isArray(d.recommendations)) {
    blocks.push({
      type: 'recommend',
      items: d.recommendations,
      reasoning: d.reasoning || '',
      riskAlertNotice: d.risk_alert_notice || '',
      reasonCode: d.reason_code || '',
      ruleVersion: d.rule_version || '',
    })
  }
  if (Array.isArray(d.holdings)) {
    blocks.push({
      type: 'holdings',
      items: d.holdings,
      industries: Array.isArray(d.industry_distribution) ? d.industry_distribution : [],
      markets: Array.isArray(d.markets) ? d.markets : [],
    })
  }
  if (d.allocation && d.allocation.ratios) {
    blocks.push({ type: 'allocation', riskLevelCode: d.allocation.risk_level_code || '', ratios: d.allocation.ratios })
  }
  if (d.entities) {
    blocks.push({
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
    blocks.push({ type: 'opCandidates', items: d.candidates })
  }
  if (props.agentType === 'operator' && d.status === 'pending_confirm' && d.pending_confirm) {
    blocks.push({
      type: 'opConfirm',
      summary: d.pending_confirm.summary || '',
      token: d.pending_confirm.confirm_token || '',
      expiresAt: Date.parse(d.pending_confirm.expires_at || '') || 0,
      params: opParamRows(d.params),
      acted: restored ? true : false,
    })
  }
  if (props.agentType === 'operator' && d.status === 'accepted' && d.result) {
    blocks.push({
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
    blocks.push({ type: 'opRejected', reason: fullText, code: d.code })
  }
  // 风控 Agent 专有字段（API 2.8/D7）：alerts 是列表（数组）或详情（对象），handled 是处置结果。
  // 列表行可点开详情（emit 给页面）；编号掩码以结构化字段为准。
  if (props.agentType === 'risk' && d.alerts) {
    blocks.push({
      type: 'riskAlerts',
      detail: Array.isArray(d.alerts) ? null : d.alerts,
      items: Array.isArray(d.alerts) ? d.alerts : [],
    })
  }
  if (props.agentType === 'risk' && d.handled) {
    blocks.push({ type: 'riskHandled', result: d.handled })
  }
  for (const block of blocks) {
    if (block?.type === 'text' && block.html == null) renderBlockNow(block)
  }
  return blocks
}

// 读取服务端 SSE 流。
// delta 逐段累加实现打字机效果；final 里服务端下发的结构化字段按纯文本渲染。
// extra.confirmToken 只在业务操作页点"确认"卡片时携带（API 第五节：对话入口的二次确认）。
async function send(text, extra) {
  const query = (text ?? input.value).trim()
  if (!query || typing.value || streaming.value || restoring.value) return
  if (query.length > 2000) { store.notify('问题不能超过 2000 字', 'error'); return }
  input.value = ''
  messages.value.push({ id: nextId(), role: 'user', time: now(), blocks: [makeTextBlock(query)] })
  enforceLimit()
  typing.value = true
  scrollBottom()

  messages.value.push({
    id: nextId(), role: 'assistant', time: now(), blocks: [], streamed: true, streaming: true, completed: false,
    meta: { traceId: '', intent: '', confidence: null, degraded: [], elapsedMs: null },
  })
  const msg = messages.value[messages.value.length - 1]
  streaming.value = true
  let fullText = ''
  const sentAt = Date.now()
  const requestSession = sessionId.value
  // 发第一条消息后会话列表需要刷新（后端此时才归档、生成标题）
  const needRefreshSessions = messages.value.filter((m) => m.role === 'user').length === 1
  activeController = new AbortController()
  sessionStorage.setItem(storageKey, requestSession)

  const liveCustomerId = props.customerId === '' || props.customerId == null ? null : Number(props.customerId)
  const payload = {
    agent_type: props.agentType,
    session_id: sessionId.value,
    message: query,
    ...(Number.isFinite(liveCustomerId) ? { customer_id: liveCustomerId } : {}),
    ...(extra?.confirmToken ? { confirm_token: extra.confirmToken } : {}),
    context: { page: props.agentType },
  }

  try {
    await api.chatStream(payload, (evt) => {
      if (disposed || requestSession !== sessionId.value) return
      const d = evt.data || {}
      if (evt.event === 'meta') {
        msg.meta.traceId = d.trace_id || msg.meta.traceId
        msg.meta.intent = d.intent || ''
        msg.meta.confidence = d.confidence ?? null
      } else if (evt.event === 'delta') {
        fullText += String(d.text || '')
        const textBlock = msg.blocks.find((b) => b.type === 'text')
        if (textBlock) {
          textBlock.content = fullText
          renderBlockThrottled(textBlock)
        } else {
          msg.blocks = [makeTextBlock(fullText)]
        }
        typing.value = false
        scrollBottom()
      } else if (evt.event === 'final') {
        emit('final-data', d)
        if (d.trace_id) msg.meta.traceId = d.trace_id
        if (d.intent) msg.meta.intent = d.intent
        if (d.confidence != null) msg.meta.confidence = d.confidence
        if (Array.isArray(d.degraded)) msg.meta.degraded = d.degraded
        if (d.reply) fullText = d.reply
        msg.blocks = buildPayloadBlocks(d, fullText)
      } else if (evt.event === 'error') {
        // 用户主动停止（499 已取消）：保留已流出的正文，不出红色错误块
        if (d.code === 499 && d.message === '已取消') {
          if (!fullText && !msg.blocks.length) msg.blocks = [{ type: 'notice', tone: 'gold', content: '已停止输出' }]
          return
        }
        emit('stream-error', { code: d.code ?? 500, message: d.message || '请求失败', trace_id: d.trace_id || '' })
        const fallback = d.reply || d.data?.reply
        msg.blocks = fallback
          ? [makeTextBlock(fallback)]
          : [{ type: 'danger', content: '【' + (d.code || 500) + '】' + (d.message || '请求失败') + (d.trace_id ? ' · trace_id: ' + d.trace_id : '') }]
      } else if (evt.event === 'done') {
        msg.completed = true
      }
    }, activeController.signal)
  } catch (err) {
    msg.blocks = [{ type: 'danger', content: `【500】网络异常：${err?.message || '请稍后重试'}` }]
  } finally {
    msg.streaming = false
    msg.meta.elapsedMs = Date.now() - sentAt
    if (needRefreshSessions) sidebarRef.value?.reload?.()
    if (requestSession === sessionId.value && !disposed) {
      streaming.value = false
      typing.value = false
      activeController = null
      scrollBottom()
    }
  }
}

// 流式输出时发送键变"停止"：中断本轮回答（OQ-42）
function stopStreaming() {
  activeController?.abort()
}

// 新建对话：本地生成 session_id，发出第一条消息后由后端归档（API 2.14）
function newChat() {
  activeController?.abort()
  activeController = null
  streaming.value = false
  typing.value = false
  sessionId.value = newSessionId()
  sessionStorage.removeItem(storageKey)
  messages.value = []
  input.value = ''
  truncated.value = false
  emit('session-change', sessionId.value)
}
// 兼容旧页面：clear 即新建对话
const clear = newChat

// 侧栏点选历史会话：切换 session_id 并加载历史（API 2.14）
async function onSelectSession(session) {
  if (streaming.value) { store.notify('正在输出回答，请先停止或等待完成'); return }
  activeController?.abort()
  activeController = null
  typing.value = false
  sessionId.value = session.session_id
  sessionStorage.setItem(storageKey, session.session_id)
  messages.value = []
  truncated.value = false
  sidebarDrawerVisible.value = false
  emit('session-change', session.session_id)
  await restoreHistory()
}

async function restoreHistory() {
  if (streaming.value || restoring.value) return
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
    messages.value = rows.map((r) => {
      // 助手消息带归档的 final 结构化数据（API 2.14）：表格、图表、推荐等按原样还原渲染；
      // 老归档行没有 payload 时退回纯文本块。恢复的二次确认卡片令牌不落库，按已失效只读展示。
      let blocks
      if (r.role === 'assistant' && r.payload && typeof r.payload === 'object') {
        const restoredText = r.payload.reply || r.content || ''
        blocks = buildPayloadBlocks(r.payload, restoredText, { restored: true })
        if (!blocks.length) blocks = [makeTextBlock(r.content)]
      } else {
        blocks = [makeTextBlock(r.content)]
      }
      return {
        id: nextId(),
        role: r.role,
        time: fmtHistoryTime(r.create_time),
        blocks,
        // API 2.14：助手消息带 trace_id，据此可打开对应一轮的链路
        meta: r.role === 'assistant' ? {
          traceId: r.trace_id || '', intent: r.intent || '',
          confidence: r.payload?.confidence ?? null, degraded: Array.isArray(r.payload?.degraded) ? r.payload.degraded : [], elapsedMs: null,
        } : undefined,
      }
    })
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
  ElMessage.success('SQL 已复制')
}

// 助手消息操作行：复制正文（取消息里 text 块的纯文本拼接）
async function copyMessageText(msg) {
  const text = (msg.blocks || []).filter((b) => b.type === 'text').map((b) => b.content).join('\n')
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('正文已复制')
  } catch {
    ElMessage.error('复制失败，请手动复制')
  }
}

function fmtElapsed(ms) {
  if (ms == null) return ''
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}

// 降级原因的可读说明（台账2-3）：用户看到"降级"要知道具体是哪一环、退到了什么方案
const DEGRADED_REASON_LABELS = {
  embedding: '向量化服务超时或失败，改用关键词检索，语义匹配精度下降',
  milvus: '向量库（Milvus）超时或出错，改用关键词检索，语义匹配精度下降',
  rerank: '百炼重排服务失败，退回 RRF 融合排序结果',
  llm_backup: '主模型（DeepSeek）不可用，本次由备用模型（千问）回答',
  neo4j: '图数据库（Neo4j）不可用，图谱证据缺失，退回向量检索结果',
}
function degradedReasonText(codes) {
  return (codes || []).map((c) => `${DEGRADED_REASON_LABELS[c] ? DEGRADED_REASON_LABELS[c] + '（' + c + '）' : c}`).join('\n')
}

// ---------- 常见问题悬浮按钮（台账2-2）：可拖动，点击弹出分组问题，点击问题直接发送 ----------
const faqGroups = computed(() => {
  const groups = Array.isArray(props.questionGroups) && props.questionGroups.length
    ? props.questionGroups
    : (props.suggestions.length ? [{ title: '常见问题', tone: '', questions: props.suggestions }] : [])
  return groups.filter((g) => Array.isArray(g.questions) && g.questions.length)
})
// 分组图标：数据层只给字符串名，这里映射到 lucide 组件；未知名字回落到 ListTree
const FAQ_ICONS = {
  ListTree, TrendingUp, ArrowLeftRight, BarChart3, ShieldCheck, BookOpenText,
  Wallet, PieChart, Scale, UserRound, FileWarning, ClipboardList, Sparkles,
  Database, Search, MessageCircleQuestion,
  Inbox, Contact, FileText, Users, Package, Brain, GraduationCap, ShieldAlert,
}
function faqGroupIcon(g) {
  return FAQ_ICONS[g.icon] || ListTree
}
// 问题条目规范化：兼容纯字符串（旧数据/退化的 suggestions）和 { q, tech } 对象
function normFaqQuestion(item) {
  return typeof item === 'string' ? { q: item, tech: '' } : { q: item.q, tech: item.tech || '' }
}
// 左栏分组导航：默认选中第一组，切换问题集（角色变化）时重置
const faqActiveTitle = ref('')
const faqActiveGroup = computed(() =>
  faqGroups.value.find((g) => g.title === faqActiveTitle.value) || faqGroups.value[0] || null
)
function openFaq() {
  faqActiveTitle.value = faqGroups.value[0]?.title || ''
  faqVisible.value = true
}
const faqVisible = ref(false)
// 默认位置：输入框区域左下角外侧（bottom 为负，悬在输入框下缘之外），
// 26px 圆形小按钮，默认不遮挡输入框；可向上拖进对话区（台账2-2：可拖动保留）
const faqPos = ref({ left: 2, bottom: -4 })
const faqDragging = ref(false)
let dragMoved = 0
let dragBase = null

function onFaqPointerDown(e) {
  dragMoved = 0
  dragBase = { x: e.clientX, y: e.clientY, left: faqPos.value.left, bottom: faqPos.value.bottom }
  faqDragging.value = true
  e.currentTarget.setPointerCapture(e.pointerId)
}
function onFaqPointerMove(e) {
  if (!faqDragging.value || !dragBase) return
  const dx = e.clientX - dragBase.x
  const dy = e.clientY - dragBase.y
  dragMoved = Math.max(dragMoved, Math.abs(dx) + Math.abs(dy))
  const el = e.currentTarget.parentElement
  // 按钮挂在输入框区域内：横向不能拖出输入框，纵向可向上拖进对话区（参照整个对话壳）
  const shell = el?.closest('.cw')
  const maxLeft = Math.max(0, (el?.clientWidth || 600) - 34)
  const maxBottom = Math.max(0, (shell?.clientHeight || 600) - 90)
  faqPos.value = {
    left: Math.min(maxLeft, Math.max(0, dragBase.left + dx)),
    bottom: Math.min(maxBottom, Math.max(-4, dragBase.bottom + dy)),
  }
}
function onFaqPointerUp() {
  if (!faqDragging.value) return
  faqDragging.value = false
  dragBase = null
  // 位移小于 6px 视为点击而不是拖动
  if (dragMoved < 6) openFaq()
}
function sendFaqQuestion(q) {
  faqVisible.value = false
  // 点击问题填入输入框（不直发），由用户核对后 Enter 发送；越权测试类问题不会被误触发
  input.value = q
}

// v-html 里的代码块复制按钮：容器事件代理（OQ-42）
function onBodyClick(e) {
  if (isMarkdownCopyTarget(e.target)) {
    navigator.clipboard?.writeText(markdownCopyText(e.target))
    ElMessage.success('代码已复制')
  }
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
  <div class="cw">
    <div class="cw-shell glass">
      <!-- 宽屏内联会话侧栏 -->
      <SessionSidebar
        v-if="!sidebarAsDrawer"
        v-show="sidebarInlineVisible"
        ref="sidebarRef"
        :agent-type="agentType"
        :current-session-id="sessionId"
        @select="onSelectSession"
        @new="newChat"
      />

      <div class="cw-main">
        <div class="cw-topbar">
          <button type="button" class="cw-icon-btn" :title="sidebarAsDrawer ? '会话列表' : (sidebarInlineVisible ? '收起会话栏' : '展开会话栏')" @click="toggleSidebar">
            <PanelLeftClose v-if="!sidebarAsDrawer && sidebarInlineVisible" :size="16" />
            <PanelLeftOpen v-else :size="16" />
          </button>
          <div class="cw-agent-icon" :style="{ background: color }">
            <component :is="icon" :size="15" />
          </div>
          <div class="cw-topbar-text">
            <span class="cw-agent-name">{{ agentName }}</span>
            <span class="cw-agent-status tiny muted">{{ streaming ? '流式输出中…' : '在线' }}{{ agentSubtitle ? ' · ' + agentSubtitle : '' }}</span>
          </div>
        </div>

        <div class="cw-scroll">
          <div ref="bodyEl" class="cw-body" @click="onBodyClick">
            <div class="cw-column">
              <!-- 空会话欢迎区（OQ-42）：Agent 图标、欢迎语、示例问题 -->
              <div v-if="!messages.length" class="cw-welcome">
                <div class="cw-welcome-icon" :style="{ background: color }">
                  <component :is="icon" :size="30" />
                </div>
                <div class="cw-welcome-text">{{ welcome || `您好，我是${agentName}。请问有什么可以帮您？` }}</div>
                <!-- 台账2-2：示例问题不再铺在欢迎区，改由右下角可拖动的常见问题按钮打开 -->
                <div v-if="faqGroups.length" class="tiny muted" style="margin-top:14px">
                  不知道问什么？点左下角的常见问题按钮，按权限分组查看常见问题和测试问题
                </div>
              </div>

              <div v-if="truncated" class="tiny muted" style="text-align:center;margin-bottom:14px">已超过 20 轮上下文窗口，最早轮次已截掉（FR-808）。</div>

              <div v-for="msg in messages" :key="msg.id" class="msg" :class="msg.role">
                <template v-if="msg.role === 'assistant'">
                  <div class="msg-avatar" :style="{ background: color }">
                    <component :is="icon" :size="15" />
                  </div>
                </template>
                <div class="msg-content">
                  <!-- 等待首个 delta 的转圈动画画在这条占位消息里（台账 3：不再用独立行，
                       保证每次提问只有一条助手消息） -->
                  <div v-if="msg.role === 'assistant' && showTypingInMessage(msg)" class="bubble typing typing-inline"><span></span><span></span><span></span></div>
                  <template v-for="(block, index) in msg.blocks" :key="index">
                    <!-- 正文：Markdown 安全渲染（src/utils/markdown.js，全项目唯一的 v-html 使用点，OQ-42 ②） -->
                    <!-- eslint-disable-next-line vue/no-v-html -->
                    <div v-if="block.type === 'text'" class="md-body" :class="{ 'user-bubble': msg.role === 'user' }" v-html="block.html"></div>

                    <el-alert
                      v-else-if="block.type === 'notice'"
                      class="mt-8 chat-alert"
                      :type="block.tone === 'red' ? 'error' : block.tone === 'gold' ? 'warning' : 'info'"
                      :title="block.content"
                      :closable="false"
                      show-icon
                    />

                    <div v-else-if="block.type === 'list'" class="msg-block">
                      <div class="md-body" style="padding-bottom:6px">
                        <div v-if="block.title" class="strong" style="margin-bottom:6px">{{ block.title }}</div>
                        <div v-for="(item, i) in block.items" :key="i" style="display:flex;gap:8px;padding:3px 0;font-size:12.5px">
                          <CheckCircle2 :size="14" color="#16a34a" style="flex:0 0 14px;margin-top:3px" />
                          <span>{{ item }}</span>
                        </div>
                      </div>
                    </div>

                    <!-- 来源引用：默认展开（台账2-3），带文件图标（OQ-42） -->
                    <el-collapse v-else-if="block.type === 'sources'" v-model="block.openNames" class="msg-block sources-collapse">
                      <el-collapse-item name="sources">
                        <template #title>
                          <span class="row small" style="color:#8a6b1f;gap:6px">
                            <FileText :size="14" /> 引用来源 · 共 {{ block.items.length }} 条
                          </span>
                        </template>
                        <div v-for="(s, i) in block.items" :key="i" class="source-row">
                          <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">【{{ i + 1 }}】{{ s.name }}</span>
                          <span class="muted tiny" style="width:52px;text-align:right">{{ s.score == null ? '—' : Number(s.score).toFixed(2) }}</span>
                          <el-progress :percentage="s.score == null ? 0 : Math.max(0, Math.min(100, Number(s.score) * 100))" :stroke-width="4" :show-text="false" color="#c9a84c" style="width:52px" />
                        </div>
                      </el-collapse-item>
                    </el-collapse>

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
                      <div class="md-body">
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
                      <div class="md-body">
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

                    <el-card v-else-if="block.type === 'purchasable'" shadow="never" class="msg-block">
                      <template #header>
                        <div class="row small strong">可购买产品（服务端按风评等级筛选，按风险从低到高排列）</div>
                      </template>
                      <el-table :data="block.items" size="small" style="width:100%">
                        <el-table-column prop="product_name" label="产品" min-width="150" show-overflow-tooltip>
                          <template #default="{ row }">
                            <span>{{ row.product_name }}</span>
                            <el-tag v-if="row.held" size="small" type="success" effect="plain" style="margin-left:6px">已持有</el-tag>
                          </template>
                        </el-table-column>
                        <el-table-column label="类型" width="96">
                          <template #default="{ row }">{{ row.product_type || '—' }}</template>
                        </el-table-column>
                        <el-table-column label="风险" width="64" align="center">
                          <template #default="{ row }">
                            <el-tag v-if="row.risk_level" size="small" :type="row.risk_level === 'R1' ? 'success' : row.risk_level === 'R2' ? 'primary' : row.risk_level === 'R3' ? 'warning' : 'danger'">{{ row.risk_level }}</el-tag>
                            <span v-else>—</span>
                          </template>
                        </el-table-column>
                        <el-table-column label="起投（元）" width="110" align="right">
                          <template #default="{ row }">{{ row.min_amount ?? '—' }}</template>
                        </el-table-column>
                        <el-table-column label="期限" width="90" align="right">
                          <template #default="{ row }">{{ row.term_days ? row.term_days + ' 天' : '开放式' }}</template>
                        </el-table-column>
                        <el-table-column label="申购费率" width="96" align="right">
                          <template #default="{ row }">{{ row.purchase_fee_rate ?? '—' }}</template>
                        </el-table-column>
                      </el-table>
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

                    <!-- 业务操作 Agent：拒绝块（API 2.2 rejected），正文已在正文里，这里补原因码 -->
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

                  <!-- 助手消息操作行（OQ-42）：复制、查看链路、耗时、意图、降级；
                       流式输出中不显示（此时正文未完成，操作行会是"空的第二条回复"观感来源） -->
                  <div v-if="msg.role === 'assistant' && !msg.streaming" class="msg-actions">
                    <button type="button" class="msg-action-btn" title="复制正文" @click="copyMessageText(msg)">
                      <Copy :size="13" />
                    </button>
                    <el-tooltip :content="msg.meta?.traceId ? '查看调用链路' : '该消息没有链路（历史消息或早期数据）'" placement="top">
                      <span>
                        <button type="button" class="msg-action-btn" :disabled="!msg.meta?.traceId" @click="openTrace(msg.meta?.traceId)">
                          <Workflow :size="13" />
                        </button>
                      </span>
                    </el-tooltip>
                    <span v-if="msg.meta?.elapsedMs != null" class="msg-chip" title="本轮回答耗时"><Timer :size="11" />{{ fmtElapsed(msg.meta.elapsedMs) }}</span>
                    <span v-if="msg.meta?.intent" class="msg-chip" :title="msg.meta.confidence != null ? `置信度 ${Number(msg.meta.confidence).toFixed(2)}` : '意图'"><Tag :size="11" />{{ msg.meta.intent }}</span>
                    <el-tooltip v-if="msg.meta?.degraded?.length" placement="top" :show-after="100">
                      <template #content><div style="max-width:320px;white-space:pre-line">降级原因：{{ degradedReasonText(msg.meta.degraded) }}</div></template>
                      <span class="msg-chip msg-chip-warn"><AlertTriangle :size="11" />降级</span>
                    </el-tooltip>
                  </div>
                  <div class="msg-time">{{ msg.time }}<span v-if="msg.streamed"> · SSE 流式输出 {{ msg.streaming ? '…' : (msg.completed ? '· [DONE]' : '· 已中断') }}</span></div>
                </div>
              </div>

              <!-- 独立转圈行仅在没有助手占位消息时出现（例如异常场景），正常流程不会渲染 -->
              <div v-if="typing && showStandaloneTypingRow(messages)" class="msg assistant">
                <div class="msg-avatar" :style="{ background: color }">
                  <component :is="icon" :size="15" />
                </div>
                <div class="bubble typing"><span></span><span></span><span></span></div>
              </div>
            </div>
          </div>
        </div>

        <!-- 底部大输入框（OQ-42）：Enter 发送、Shift+Enter 换行，流式时发送键变停止 -->
        <div class="cw-input">
          <!-- 常见问题悬浮按钮（台账2-2）：可拖动，点击打开分组问题弹框；
               紧凑圆形图标按钮，默认悬在输入框左下角之外，不遮挡输入区 -->
          <button
            v-if="faqGroups.length"
            type="button"
            class="cw-faq-btn"
            :class="{ dragging: faqDragging }"
            :style="{ left: faqPos.left + 'px', bottom: faqPos.bottom + 'px', background: color }"
            title="常见问题（可拖动）"
            aria-label="常见问题"
            @pointerdown="onFaqPointerDown"
            @pointermove="onFaqPointerMove"
            @pointerup="onFaqPointerUp"
            @pointercancel="faqDragging = false"
          >
            <MessageCircleQuestion :size="15" />
          </button>
          <div class="cw-input-inner">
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
            <el-tooltip v-if="streaming" content="停止输出" placement="top">
              <button type="button" class="cw-send-btn is-stop" @click="stopStreaming"><Square :size="13" /></button>
            </el-tooltip>
            <el-tooltip v-else content="发送（Enter）" placement="top">
              <button type="button" class="cw-send-btn" :disabled="!input.trim() || typing || restoring" @click="send()"><Send :size="14" /></button>
            </el-tooltip>
          </div>
          <div class="tiny muted" style="text-align:center;margin-top:6px">Enter 发送 · Shift+Enter 换行 · 内容由服务端生成，请注意核实</div>
        </div>
      </div>
    </div>

    <!-- 右侧 context 列：宽屏与对话并排，窄屏堆到对话下面 -->
    <div v-if="hasContext && contextSideBySide" class="cw-context">
      <el-space direction="vertical" fill style="width:100%" :size="16">
        <slot name="context" />
      </el-space>
    </div>
    <div v-if="hasContext && !contextSideBySide" class="cw-context is-below">
      <el-space direction="vertical" fill style="width:100%" :size="16">
        <slot name="context" />
      </el-space>
    </div>

    <!-- 窄屏会话侧栏抽屉 -->
    <el-drawer v-model="sidebarDrawerVisible" direction="ltr" size="280px" :with-header="false" class="session-drawer">
      <SessionSidebar
        :agent-type="agentType"
        :current-session-id="sessionId"
        @select="onSelectSession"
        @new="newChat(); sidebarDrawerVisible = false"
      />
    </el-drawer>

    <!-- 调用链路抽屉（OQ-42：右侧划出） -->
    <TraceDrawer v-model="traceVisible" :trace-id="traceId" />

    <el-dialog v-model="faqVisible" width="min(720px, 94vw)" class="faq-dialog">
      <template #header>
        <div class="faq-header">
          <span class="faq-header-title">{{ agentName }} · 常见问题</span>
          <span v-if="agentSubtitle" class="tiny muted">{{ agentName }}：{{ agentSubtitle }}。</span>
        </div>
      </template>
      <div class="faq-layout">
        <!-- 左栏：分组导航，数字是该组问题数 -->
        <nav class="faq-nav">
          <button
            v-for="g in faqGroups"
            :key="g.title"
            type="button"
            class="faq-nav-item"
            :class="{ active: faqActiveGroup && faqActiveGroup.title === g.title, 'is-danger': g.tone === 'danger' }"
            @click="faqActiveTitle = g.title"
          >
            <component :is="faqGroupIcon(g)" :size="15" class="faq-nav-icon" />
            <span class="faq-nav-text">{{ g.title }}</span>
            <span class="faq-nav-count">{{ g.questions.length }}</span>
          </button>
        </nav>
        <!-- 右栏：当前分组的卡片问题，小字是技术点 -->
        <div v-if="faqActiveGroup" class="faq-panel">
          <div class="faq-panel-title" :class="{ 'is-danger': faqActiveGroup.tone === 'danger' }">
            <el-tag v-if="faqActiveGroup.tone === 'danger'" size="small" type="danger" effect="plain">越权测试</el-tag>
            {{ faqActiveGroup.title }}
          </div>
          <button
            v-for="item in faqActiveGroup.questions.map(normFaqQuestion)"
            :key="item.q"
            type="button"
            class="faq-card"
            :class="{ 'is-danger': faqActiveGroup.tone === 'danger' }"
            @click="sendFaqQuestion(item.q)"
          >
            <span class="faq-card-body">
              <span class="faq-card-q">{{ item.q }}</span>
              <span v-if="item.tech" class="faq-card-tech">{{ item.tech }}</span>
            </span>
            <ChevronRight :size="16" class="faq-card-arrow" />
          </button>
        </div>
      </div>
      <template #footer>
        <div class="tiny muted" style="text-align:center">点击问题将填入输入框，可按 Enter 直接发送</div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 高度与对话壳对齐（100vh - 190px 预留页头与页面边距）：三栏都不会超出视口，
   右侧栏内容超出时在栏内滚动（台账 5：1440×900 不被截断） */
.cw {
  display: flex; gap: 16px; align-items: stretch;
  height: calc(100vh - 190px);
  min-height: 580px;
  position: relative;
}
.cw-shell {
  flex: 1;
  min-width: 0;
  display: flex;
  border-radius: var(--radius);
  overflow: hidden;
  height: calc(100vh - 190px);
  min-height: 580px;
}
/* 对话面板本身更透，让里面的气泡、结构化块的玻璃层次看得出来；减弱透明和窄屏时按全局变量回到实底 */
@supports (backdrop-filter: blur(1px)) {
  @media (min-width: 769px) {
    html:not(.reduce-transparency) .cw-shell { background: rgba(255, 255, 255, 0.36); }
  }
}
.cw-main { flex: 1; min-width: 0; display: flex; flex-direction: column; }

.cw-topbar {
  display: flex; align-items: center; gap: 10px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--glass-border);
}
.cw-icon-btn {
  border: none; background: transparent; padding: 5px; border-radius: 7px;
  color: var(--text-secondary); display: inline-flex; align-items: center; cursor: pointer;
}
.cw-icon-btn:hover { background: rgba(255, 255, 255, 0.72); color: var(--text); }
.cw-agent-icon { width: 30px; height: 30px; border-radius: 9px; display: grid; place-items: center; color: #fff; flex: 0 0 30px; }
.cw-topbar-text { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.cw-agent-name { font-weight: 700; font-size: 13.5px; color: var(--navy-900); }

.cw-scroll { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.cw-body {
  flex: 1; overflow-y: auto; padding: 20px 16px 8px;
  background: rgba(248, 250, 253, 0.42);
}
html.reduce-transparency .cw-body { background: var(--surface-soft); }
/* 内容列居中、限宽（OQ-42：约 800px） */
.cw-column { max-width: 800px; margin: 0 auto; }

/* 空会话欢迎区 */
.cw-welcome { display: flex; flex-direction: column; align-items: center; padding: 9vh 16px 30px; text-align: center; }
.cw-welcome-icon {
  width: 62px; height: 62px; border-radius: 18px;
  display: grid; place-items: center; color: #fff;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.16);
}
.cw-welcome-text { margin-top: 16px; font-size: 14px; line-height: 1.9; color: var(--text); max-width: 560px; }
.cw-suggestion-chip {
  border: 1px solid var(--glass-border);
  background: var(--glass-content-bg);
  border-radius: 999px;
  padding: 7px 15px;
  font-size: 12.5px;
  color: var(--text-secondary);
  cursor: pointer;
  transition: all 150ms ease-out;
}
.cw-suggestion-chip:hover {
  color: var(--navy-900);
  background: rgba(255, 255, 255, 0.92);
  border-color: var(--gold-500);
  transform: translateY(-1px);
}
html.reduce-transparency .cw-suggestion-chip { background: #fff; }
/* 常见问题悬浮按钮（台账2-2）：紧凑圆形图标按钮，默认不遮挡输入框 */
.cw-faq-btn {
  position: absolute; z-index: 20;
  width: 26px; height: 26px; padding: 0; border-radius: 50%;
  border: none; color: #fff; cursor: grab;
  display: grid; place-items: center;
  box-shadow: 0 4px 12px rgba(15, 27, 51, 0.26);
  touch-action: none; user-select: none;
  transition: box-shadow 160ms ease-out, transform 160ms ease-out;
}
.cw-faq-btn:hover { transform: translateY(-1px); box-shadow: 0 6px 16px rgba(15, 27, 51, 0.32); }
.cw-faq-btn.dragging { cursor: grabbing; transition: none; transform: scale(1.05); }
/* 常见问题弹框：左栏分组导航 + 右栏卡片问题（问题下小字是技术点） */
.faq-header { display: flex; flex-direction: column; gap: 3px; }
.faq-header-title { font-weight: 700; font-size: 15px; color: var(--navy-900); }
.faq-layout { display: flex; gap: 14px; min-height: 320px; max-height: 62vh; }
.faq-nav {
  flex: 0 0 168px; display: flex; flex-direction: column; gap: 2px;
  border-right: 1px solid var(--glass-border); padding-right: 10px; overflow-y: auto;
}
.faq-nav-item {
  display: flex; align-items: center; gap: 8px; padding: 8px 10px;
  border: none; border-radius: 8px; background: transparent; cursor: pointer;
  color: var(--text-secondary); font-size: 12.5px; text-align: left;
}
.faq-nav-item:hover { background: rgba(255, 255, 255, 0.72); color: var(--text); }
.faq-nav-item.active { background: rgba(47, 107, 255, 0.1); color: var(--navy-900); font-weight: 600; }
.faq-nav-item.is-danger { color: #b91c1c; }
.faq-nav-item.is-danger.active { background: rgba(254, 242, 242, 0.9); }
.faq-nav-icon { flex: 0 0 auto; }
.faq-nav-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.faq-nav-count { flex: 0 0 auto; font-size: 11px; color: var(--text-secondary); }
.faq-panel { flex: 1; min-width: 0; overflow-y: auto; padding-right: 4px; }
.faq-panel-title {
  font-weight: 700; font-size: 13.5px; color: var(--navy-900);
  display: flex; align-items: center; gap: 8px; margin-bottom: 10px;
}
.faq-panel-title.is-danger { color: #b91c1c; }
.faq-card {
  display: flex; align-items: center; gap: 10px; width: 100%;
  padding: 12px 14px; margin-bottom: 10px;
  border: 1px solid var(--glass-border); border-radius: 10px;
  background: rgba(255, 255, 255, 0.55); cursor: pointer; text-align: left;
  transition: background .15s, border-color .15s;
}
.faq-card:hover { background: rgba(255, 255, 255, 0.92); border-color: rgba(47, 107, 255, 0.35); }
.faq-card.is-danger:hover { border-color: rgba(220, 38, 38, 0.45); }
.faq-card-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.faq-card-q { font-size: 13px; font-weight: 600; color: var(--navy-900); }
.faq-card.is-danger .faq-card-q { color: #b91c1c; }
.faq-card-tech { font-size: 11px; color: var(--text-secondary); }
.faq-card-arrow { flex: 0 0 auto; color: var(--text-secondary); }
html.reduce-transparency .faq-card { background: #fff; }
html.reduce-transparency .faq-nav-item:hover { background: #f3f4f6; }

/* 消息：用户右气泡，助手无气泡带头像（OQ-42） */
.msg { display: flex; gap: 10px; margin-bottom: 22px; align-items: flex-start; }
.msg.user { flex-direction: row-reverse; }
.msg-avatar {
  flex: 0 0 30px; width: 30px; height: 30px; border-radius: 9px;
  display: grid; place-items: center; color: #fff;
}
.msg-content { max-width: min(680px, 88%); min-width: 0; }
.msg.assistant .msg-content { width: 100%; max-width: calc(100% - 40px); }
.msg.user .msg-content { display: flex; flex-direction: column; align-items: flex-end; }
.msg-block { margin-top: 10px; }
.msg-time { font-size: 10px; color: var(--text-secondary); margin-top: 5px; }
.msg.user .msg-time { text-align: right; }
.bubble.typing { padding: 13px 15px; }
/* 画在占位消息正文区的转圈：无气泡底色，与后续正文同一位置 */
.bubble.typing-inline { padding: 4px 2px 0; }
.typing span { display: inline-block; width: 5px; height: 5px; margin: 0 2px; border-radius: 50%; background: var(--muted); animation: blink 1.2s infinite; }
.typing span:nth-child(2) { animation-delay: .18s; }.typing span:nth-child(3) { animation-delay: .36s; }
@keyframes blink { 0%, 60%, 100% { opacity: .25; transform: translateY(0); } 30% { opacity: 1; transform: translateY(-3px); } }

/* 用户消息右气泡：深藏青白字；助手正文无气泡 */
:deep(.user-bubble) {
  background: rgba(18, 36, 68, 0.88);
  border-radius: 12px;
  border-bottom-right-radius: 3px;
  padding: 11px 15px;
  color: #fff;
}
html.reduce-transparency :deep(.user-bubble) { background: var(--navy-800); }
:deep(.user-bubble p), :deep(.user-bubble li) { color: #fff; }
:deep(.user-bubble a) { color: var(--gold-400); }

/* 助手消息操作行：一排小图标（OQ-42） */
.msg-actions { display: flex; align-items: center; gap: 4px; margin-top: 7px; flex-wrap: wrap; }
.msg-action-btn {
  border: none; background: transparent; padding: 4px; border-radius: 6px;
  color: var(--muted); display: inline-flex; align-items: center; cursor: pointer;
  transition: all 130ms ease-out;
}
.msg-action-btn:hover:not(:disabled) { background: rgba(255, 255, 255, 0.85); color: var(--navy-800); }
.msg-action-btn:disabled { opacity: 0.35; cursor: not-allowed; }
.msg-chip {
  display: inline-flex; align-items: center; gap: 3px;
  font-size: 10.5px; color: var(--text-secondary);
  padding: 2px 7px; border-radius: 999px;
  background: rgba(255, 255, 255, 0.55);
  border: 1px solid var(--glass-border);
}
html.reduce-transparency .msg-chip { background: #f1f5f9; }
.msg-chip-warn { color: #92650a; border-color: rgba(224, 138, 11, 0.4); }

/* 底部大输入框（OQ-42：圆角大输入框） */
.cw-input { padding: 12px 18px 10px; border-top: 1px solid var(--glass-border); background: var(--glass-bg); position: relative; }
.cw-input-inner {
  display: flex; align-items: flex-end; gap: 8px;
  max-width: 800px; margin: 0 auto;
  border: 1px solid var(--glass-border);
  border-radius: 16px;
  background: var(--glass-content-bg);
  padding: 8px 8px 8px 14px;
  transition: border-color 160ms ease-out, box-shadow 160ms ease-out;
}
.cw-input-inner:focus-within {
  border-color: var(--navy-600);
  box-shadow: 0 0 0 3px rgba(41, 71, 119, 0.12);
  background: rgba(255, 255, 255, 0.94);
}
.cw-input-inner :deep(.el-textarea__inner) {
  background: transparent !important;
  box-shadow: none !important;
  padding: 4px 0;
  font-size: 13.5px;
}
.cw-send-btn {
  flex: 0 0 34px; width: 34px; height: 34px;
  border: none; border-radius: 11px;
  background: var(--navy-800); color: var(--gold-400);
  display: grid; place-items: center; cursor: pointer;
  transition: all 150ms ease-out;
}
.cw-send-btn:hover:not(:disabled) { background: var(--navy-700); transform: translateY(-1px); }
.cw-send-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.cw-send-btn.is-stop { background: var(--red); color: #fff; }

/* 右侧 context 列：宽屏并排独立滚动（高度取对话壳，内容超出在栏内滚动，不被截断）；
   内嵌一层留出卡片阴影空间，避免滚动容器裁剪 */
.cw-context { width: 340px; flex: 0 0 340px; overflow-y: auto; height: 100%; }
.cw-context > .el-space { padding: 2px 2px 10px; }
.cw-context.is-below { display: none; }

/* 来源引用折叠块 */
.sources-collapse { border: 1px solid rgba(201, 168, 76, 0.4); border-radius: 9px; background: rgba(255, 253, 247, 0.75); padding: 0 12px; }
.sources-collapse :deep(.el-collapse-item__header) { border-bottom: none; height: 36px; background: transparent; }
.sources-collapse :deep(.el-collapse-item__wrap) { border-bottom: none; background: transparent; }
.sources-collapse.el-collapse { border-top: none; border-bottom: none; }

@media (max-width: 1249px) {
  .cw { flex-direction: column; height: auto; min-height: 0; }
  .cw-context.is-below { display: block; width: 100%; flex: none; height: auto; overflow: visible; }
}
@media (max-width: 900px) {
  .cw-shell { height: calc(100vh - 170px); min-height: 480px; }
}
</style>
