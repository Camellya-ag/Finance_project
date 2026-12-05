<script setup>
import { ref, nextTick, defineProps, defineExpose, defineEmits, computed, onUnmounted, onMounted } from 'vue'
import {
  FileText, Send, RotateCcw, ShieldAlert, CheckCircle2, Copy, Bot,
} from 'lucide-vue-next'
import api, { USE_MOCK } from '../api/index.js'
import { store } from '../store.js'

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
const emit = defineEmits(['confirm', 'decline', 'session-change', 'final-data', 'stream-error'])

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
async function send(text) {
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
            msg.blocks.push({
              type: 'sql',
              sql: d.sql || '',
              columns: d.query_result?.columns || [],
              rows: d.query_result?.rows || [],
              rowCount: d.query_result?.total_rows ?? (d.query_result?.rows || []).length,
              limited: Boolean(d.query_result?.truncated),
              cacheHit: d.cached,
            })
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

defineExpose({ pushAssistant, messages, sessionId, clear, restoreHistory })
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
                <el-table v-if="block.items.length" :data="block.items" size="small" style="width:100%">
                  <el-table-column prop="product_name" label="产品" min-width="160" />
                  <el-table-column prop="product_type" label="类型" width="100" />
                  <el-table-column prop="risk_level" label="风险" width="64" align="center" />
                  <el-table-column prop="current_value" label="市值（元）" width="130" align="right" />
                  <el-table-column prop="profit_loss" label="盈亏（元）" width="120" align="right" />
                </el-table>
                <el-empty v-else description="暂无持仓" :image-size="48" />
                <template v-if="block.industries.length">
                  <div class="small strong mt-12" style="margin-bottom:6px">行业分布（市值乘行业权重）</div>
                  <el-table :data="block.industries" size="small" style="width:100%">
                    <el-table-column prop="industry" label="行业" min-width="120" />
                    <el-table-column label="占比" width="110" align="right">
                      <template #default="{ row }">{{ Number(row.ratio).toFixed(2) }}%</template>
                    </el-table-column>
                  </el-table>
                </template>
                <div v-if="block.markets.length" class="mt-12 row wrap tiny">
                  <span class="muted">持仓穿透市场：</span>
                  <el-tag v-for="m in block.markets" :key="m" size="small" type="info" effect="plain" style="margin-right:6px">{{ m }}</el-tag>
                </div>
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
            :disabled="!input.trim() || typing || streaming || restoring"
            @click="send()"
          ><Send :size="14" style="margin-right:4px" />发送</el-button>
        </div>
      </div>
    </el-card>
    </el-col>

    <el-col :xs="24" :lg="7"><el-space direction="vertical" fill style="width:100%" :size="16">
      <slot name="context" />
    </el-space></el-col>
  </el-row>
</template>
