<script setup>
import { ref, nextTick, defineProps, defineExpose, defineEmits, computed, onUnmounted, onMounted } from 'vue'
import {
  FileText, Sparkles, Send, RotateCcw, ShieldCheck, ShieldAlert, CheckCircle2,
  XCircle, Clock3, Copy, CircleAlert, Bot,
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
})
const emit = defineEmits(['confirm', 'decline', 'session-change'])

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

  const payload = {
    agent_type: props.agentType,
    session_id: sessionId.value,
    message: query,
    ...(USE_MOCK ? { customer_id: store.customerId, role: store.role, user_name: store.user?.name || '' } : {}),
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
        if (USE_MOCK && Array.isArray(d.display_blocks) && d.display_blocks.length) {
          msg.blocks = d.display_blocks
        } else {
          if (d.reply) fullText = d.reply
          msg.blocks = fullText ? [{ type: 'text', content: fullText }] : []
          const sources = d.fallback ? [] : (d.source_references || d.sources || [])
          if (sources.length) msg.blocks.push({ type: 'sources', items: sources.map((r) => ({ ...r, name: r.title && r.source ? `${r.title} · ${r.source}` : (r.title || r.source || '知识来源') })) })
        }
      } else if (evt.event === 'error') {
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
  if (e.key === 'Enter' && !e.shiftKey) {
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
  <div class="chat-layout">
    <section class="card chat-card">
      <div class="chat-head">
        <div class="chat-agent">
          <div class="chat-agent-icon" :style="{ background: color }">
            <component :is="icon" :size="19" />
          </div>
          <div>
            <div class="chat-agent-name">{{ agentName }}</div>
            <div class="chat-agent-status"><span class="dot"></span> {{ streaming ? 'SSE 流式输出中…' : '在线' }} · {{ agentSubtitle || (USE_MOCK ? 'Mock 推理服务已就绪' : '客服服务已连接') }}</div>
          </div>
        </div>
        <div class="row" style="gap:8px">
          <span class="tag tag-gray mono" :title="sessionId">会话 {{ sessionId.slice(-8) }}</span>
          <button v-if="!USE_MOCK" class="btn btn-sm" :disabled="streaming || restoring" @click="restoreHistory">{{ restoring ? '恢复中…' : '恢复历史' }}</button>
          <button class="btn btn-sm" :disabled="restoring" @click="clear"><RotateCcw :size="13" /> 新会话</button>
        </div>
      </div>

      <div ref="bodyEl" class="chat-body">
        <p class="chat-date">{{ USE_MOCK ? '今天 · 演示会话（所有回答均为 Mock 数据，归档前已脱敏）' : '当前会话 · 回复及知识来源均由服务端返回' }}</p>
        <div v-if="truncated" class="tiny muted mb-12">已超过 20 轮上下文窗口，最早轮次已截掉（FR-808）。</div>

        <div v-for="msg in messages" :key="msg.id" class="msg" :class="msg.role">
          <div class="msg-avatar" :style="{ background: msg.role === 'user' ? '#94a3b8' : color }">
            {{ msg.role === 'user' ? '我' : 'AI' }}
          </div>
          <div class="msg-content">
            <template v-for="(block, index) in msg.blocks" :key="index">
              <div v-if="block.type === 'text'" class="bubble">{{ block.content }}</div>

              <div v-else-if="block.type === 'notice'" class="notice mt-8" :class="block.tone || ''">
                <Sparkles :size="14" style="flex:0 0 14px;margin-top:3px" />
                <span>{{ block.content }}</span>
              </div>

              <div v-else-if="block.type === 'list'" class="msg-block">
                <div class="bubble" style="padding-bottom:6px">
                  <div v-if="block.title" class="strong" style="margin-bottom:6px">{{ block.title }}</div>
                  <div v-for="(item, i) in block.items" :key="i" style="display:flex;gap:8px;padding:3px 0;font-size:12.5px">
                    <CheckCircle2 :size="14" color="#16a34a" style="flex:0 0 14px;margin-top:3px" />
                    <span>{{ item }}</span>
                  </div>
                </div>
              </div>

              <div v-else-if="block.type === 'sources'" class="msg-block source-card">
                <div class="row small strong mb-12" style="color:#8a6b1f">
                  <FileText :size="14" /> 引用来源 · 共 {{ block.items.length }} 条
                </div>
                <div v-for="(s, i) in block.items" :key="i" class="source-row">
                  <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">【{{ i + 1 }}】{{ s.name }}</span>
                  <span class="muted tiny" style="width:52px;text-align:right">{{ Number(s.score).toFixed(2) }}</span>
                  <span class="score-bar"><i :style="{ width: `${Number(s.score) * 100}%` }"></i></span>
                </div>
              </div>

              <div v-else-if="block.type === 'products'" class="msg-block">
                <div v-if="block.note" class="notice gold mb-12">{{ block.note }}</div>
                <div v-for="(p, i) in block.items" :key="i" class="product-rec">
                  <div class="p-head">
                    <span class="p-name">{{ i + 1 }}. {{ p.name }}</span>
                    <span class="tag" :class="p.risk === 'R1' ? 'tag-green' : p.risk === 'R2' ? 'tag-blue' : p.risk === 'R3' ? 'tag-amber' : 'tag-red'">{{ p.risk }}</span>
                  </div>
                  <div class="p-meta">
                    <span>预期年化 <b style="color:#16a34a">{{ p.return }}</b></span>
                    <span>起投 {{ p.min }}</span>
                    <span>匹配度 {{ p.match }}</span>
                  </div>
                  <div class="p-reason">{{ p.reason }}</div>
                </div>
              </div>

              <div v-else-if="block.type === 'sql'" class="msg-block">
                <div class="code-block">
                  <div class="code-head"><span>SQL · 只读校验通过 · 注入 {{ block.injectedTables || 3 }} 张表 · {{ block.fewShots || 3 }} 个 few-shot</span><button class="btn btn-sm btn-ghost" style="color:#dcc071" @click="copySql(block.sql)"><Copy :size="12" /> 复制</button></div>
                  {{ block.sql }}
                </div>
                <div class="card mt-8" style="overflow:hidden">
                  <table class="table">
                    <thead><tr><th v-for="c in block.columns" :key="c">{{ c }}</th></tr></thead>
                    <tbody>
                      <tr v-for="(row, ri) in block.rows" :key="ri">
                        <td v-for="(cell, ci) in row" :key="ci" :class="{ num: ci > 0 }">{{ cell }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div v-if="block.tableNote" class="notice gold mt-8" style="font-size:11.5px"><Clock3 :size="14" style="flex:0 0 14px;margin-top:2px" /><span>{{ block.tableNote }}</span></div>
                <div class="notice mt-8">
                  <Sparkles :size="14" style="flex:0 0 14px;margin-top:3px" />
                  <span><b>结果解读：</b>{{ block.interpretation }}</span>
                </div>
                <div class="muted tiny mt-8">
                  共 {{ block.rowCount ?? block.rows.length }} 行{{ block.limited ? '（已截断至 100 行）' : '' }} · 传给 LLM {{ block.llmRows ?? Math.min(10, block.rows.length) }} 行 / 共 {{ block.rowCount ?? block.rows.length }} 行 · 执行耗时 {{ block.time || '0.92 s' }} · 命中缓存：{{ block.cacheHit ? '是' : '否' }} · 数据时点 {{ block.dataTime || '2026-12-04 16:00' }}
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

              <div v-else-if="block.type === 'danger'" class="msg-block notice red">
                <CircleAlert :size="15" style="flex:0 0 15px;margin-top:3px" />
                <span>{{ block.content }}</span>
              </div>

              <div v-else-if="block.type === 'confirm'" class="msg-block card" style="border-color:#f3e6bd;background:#fffdf7">
                <div class="card-head" style="border-color:#f3e6bd;padding:12px 16px">
                  <span class="card-title"><ShieldAlert :size="15" color="#e08a0b" /> 待二次确认</span>
                  <span class="tag tag-amber">绑定经办人 · 剩余 {{ remaining(block) }}</span>
                </div>
                <div style="padding:8px 16px 14px">
                  <div v-for="(row, i) in block.rows" :key="i" class="kv"><span>{{ row[0] }}</span><span>{{ row[1] }}</span></div>
                  <div class="muted tiny mt-12">{{ block.tip || '请在弹窗中点击“确认执行”；超时、换人或参数变更均视为未确认，需重新发起。' }}</div>
                  <div class="row mt-12" style="gap:8px">
                    <button class="btn btn-sm btn-gold" @click="confirmBlock(block, true)">确认执行</button>
                    <button class="btn btn-sm" @click="confirmBlock(block, false)">取消</button>
                  </div>
                </div>
              </div>

              <div v-else-if="block.type === 'result'" class="msg-block card" style="padding:14px 16px">
                <div class="row" style="align-items:flex-start">
                  <CheckCircle2 :size="17" color="#16a34a" style="flex:0 0 17px;margin-top:2px" />
                  <div>
                    <div class="strong" style="color:#166534">{{ block.title }}</div>
                    <div v-for="(row, i) in block.rows" :key="i" class="kv"><span>{{ row[0] }}</span><span>{{ row[1] }}</span></div>
                  </div>
                </div>
              </div>

              <div v-else-if="block.type === 'alert'" class="msg-block card" style="padding:14px 16px;border-left:3px solid #dc2626">
                <div class="row small"><ShieldAlert :size="15" color="#dc2626" /><b>{{ block.title }}</b><span class="tag tag-red">{{ block.level }}</span></div>
                <div class="muted small mt-8">{{ block.detail }}</div>
              </div>

              <div v-else-if="block.type === 'compare'" class="msg-block">
                <div class="bubble">
                  <div class="strong mb-12">{{ block.title }}</div>
                  <div v-for="(row, i) in block.rows" :key="i" class="row small" style="justify-content:space-between;padding:7px 0;border-bottom:1px dashed var(--border)">
                    <span>{{ row[0] }}</span><span class="strong" :style="{ color: row[2] }">{{ row[1] }}</span>
                  </div>
                </div>
              </div>
            </template>
            <div class="msg-time">{{ msg.time }}<span v-if="msg.streamed"> · SSE 流式输出 {{ msg.streaming ? '…' : (msg.completed ? '· [DONE]' : '· 已中断') }}</span></div>
          </div>
        </div>

        <div v-if="typing" class="msg assistant">
          <div class="msg-avatar" :style="{ background: color }">AI</div>
          <div class="bubble typing"><span></span><span></span><span></span></div>
        </div>
      </div>

      <div class="chat-input">
        <div class="quick-prompts">
          <button v-for="s in suggestions" :key="s" class="quick-prompt" @click="send(s)">{{ s }}</button>
        </div>
        <div class="input-row">
          <textarea v-model="input" :placeholder="placeholder" rows="1" :disabled="streaming || restoring" maxlength="2000" @keydown="onKeydown"></textarea>
          <button class="send-btn" :disabled="!input.trim() || typing || streaming || restoring" @click="send()"><Send :size="15" /> 发送</button>
        </div>
      </div>
    </section>

    <aside class="grid" style="gap:16px">
      <slot name="context" />
    </aside>
  </div>
</template>
