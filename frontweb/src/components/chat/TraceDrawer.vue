<script setup>
// 右侧调用链路抽屉（OQ-42）：按 trace_id 拉取一轮对话的完整链路；
// 顶部摘要可一键复制 JSON；主体瀑布图按 parent_id 建树，状态用颜色和图标同时区分。
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  BrainCircuit, Compass, Database, FileBox, GitBranch, CheckCircle2, XCircle, SkipForward,
  Copy, Archive, Bell, ShieldCheck, HandMetal, Package, Clock3, FileWarning, FileText, ChevronRight,
} from 'lucide-vue-next'
import api from '../../api/index.js'
import { buildTraceRows, traceBarGeometry } from '../../utils/traceTree.js'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  traceId: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue'])

const loading = ref(false)
const trace = ref(null)
// '' 正常 | 'expired' 链路不存在或已过期 | 'error' 其他错误
const state = ref('')
const errorMessage = ref('')
const expanded = ref(new Set())

const KIND_META = {
  memory: { icon: BrainCircuit, label: '记忆' },
  intent: { icon: Compass, label: '意图' },
  retrieval: { icon: FileText, label: '检索' },
  graph: { icon: GitBranch, label: '图谱' },
  llm: { icon: BrainCircuit, label: 'LLM' },
  tool: { icon: Package, label: '工具' },
  sql: { icon: Database, label: 'SQL' },
  guard: { icon: ShieldCheck, label: '判定' },
  confirm: { icon: HandMetal, label: '确认' },
  event: { icon: Bell, label: '事件' },
  archive: { icon: Archive, label: '归档' },
  node: { icon: FileBox, label: '节点' },
}
const STATUS_META = {
  success: { icon: CheckCircle2, label: '成功', cls: 'st-success' },
  error: { icon: XCircle, label: '失败', cls: 'st-error' },
  skipped: { icon: SkipForward, label: '跳过', cls: 'st-skipped' },
  degraded: { icon: FileWarning, label: '降级', cls: 'st-degraded' },
}
function kindMeta(kind) { return KIND_META[kind] || KIND_META.node }
function statusMeta(status) { return STATUS_META[status] || STATUS_META.success }

const rows = computed(() => buildTraceRows(trace.value?.spans || []))

watch(() => [props.modelValue, props.traceId], async ([visible, id]) => {
  if (!visible || !id) return
  loading.value = true
  trace.value = null
  state.value = ''
  expanded.value = new Set()
  const res = await api.chatTrace(id)
  loading.value = false
  if (res.code === 200 && res.data) {
    trace.value = res.data
    return
  }
  if (res.code === 404) {
    state.value = 'expired'
  } else {
    state.value = 'error'
    errorMessage.value = `【${res.code}】${res.message || '加载失败'}`
  }
}, { immediate: true })

function close() { emit('update:modelValue', false) }

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(label)
  } catch {
    ElMessage.error('复制失败，请手动复制')
  }
}
function copyTraceId() { copyText(props.traceId, 'trace_id 已复制') }
function copyAll() {
  copyText(JSON.stringify(trace.value, null, 2), '完整链路已复制')
}
function copyAttrs(span) {
  copyText(JSON.stringify(span.attrs ?? {}, null, 2), 'attrs 已复制')
}
function toggleRow(id) {
  const next = new Set(expanded.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expanded.value = next
}
function barStyle(span) {
  const { left, width } = traceBarGeometry(span, trace.value?.total_ms || 0)
  return { left: `${left}%`, width: `${width}%` }
}
function fmtMs(ms) {
  if (ms == null) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${Math.round(ms)} ms`
}
function hasAttrs(span) {
  return Boolean(span.attrs) && Object.keys(span.attrs).length > 0
}

// 链路 attrs 展示（台账2-1）：标量字段渲染成键值表，嵌套字段保留 JSON 原文；
// 两类数据分开展示，模型、温度、token 用量这类关键参数一眼可见
const ATTR_LABELS = {
  model: '模型', role: '主备', attempt: '第几次尝试', temperature: '温度', timeout_seconds: '超时（秒）',
  json_mode: 'JSON 模式', stream: '流式', tool_count: '工具数', message_count: '消息数',
  prompt_tokens: '输入 tokens', completion_tokens: '输出 tokens', reply_chars: '回复字符数',
  chunks: '输出分块数', tool_calls: '调用的工具', collection: '集合', collections: '集合',
  top_k: 'TopK', min_score: '最低分阈值', keyword_fallback: '关键词兜底', degraded: '降级',
  hit_count: '命中数', candidate_count: '候选数', vector_candidates: '向量候选',
  keyword_candidates: '关键词候选', rrf_k: 'RRF 常数 k', elapsed_ms: '耗时（ms）',
  error: '错误原因', error_type: '异常类型', status: '状态', result: '结果',
  tool: '工具', parameters: '参数', route: '路由', sql: 'SQL',
  history_len: '上文条数', turn_no: '轮次', content_len: '内容长度', memory_recalled: '召回记忆数',
  memory_tags: '记忆标签', memory_injected: '注入记忆数', permission: '权限码', resource: '资源对象',
  memory_extraction: '记忆抽取', published: '事件发布', suggestion_count: '建议问题数',
  reply_len: '回复长度', constraints: '用户约束', product_count: '产品数', source_count: '引用来源数',
  holding_count: '持仓数', transaction_count: '交易数',
  memory_items: '召回记忆明细', extracted: '抽取条数', applied: '写入条数', rejected: '拒绝条数',
  extracted_items: '抽取明细', dropped: '放弃原因', note: '说明', eligibility: '资格判定',
  confidence: '置信度', intent: '意图', standalone_query: '改写后问题',
}
function roleLabel(v) { return v === 'primary' ? '主模型' : v === 'backup' ? '备用模型' : v }
function fmtScalar(key, value, spanKind) {
  if (key === 'role' && (value === 'primary' || value === 'backup')) return roleLabel(value)
  if (typeof value === 'boolean') return value ? '是' : '否'
  return String(value)
}

// role 键在 LLM 节点是主备模型（primary/backup），在归档节点是消息角色（user/assistant），按 kind 区分标签
function keyLabel(key, span) {
  if (key === 'role') return span.kind === 'llm' ? '主备' : '角色'
  return ATTR_LABELS[key] || key
}

function attrsView(span) {
  const attrs = span.attrs ?? {}
  const rows = []
  const nested = {}
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null) continue
    const isScalar = typeof value !== 'object'
    const isFlatList = Array.isArray(value) && value.length && value.every((x) => typeof x !== 'object')
    if (isScalar || isFlatList) {
      rows.push([keyLabel(key, span), isFlatList ? value.join('、') : fmtScalar(key, value, span.kind)])
    } else {
      nested[key] = value
    }
  }
  return { rows, nestedJson: Object.keys(nested).length ? JSON.stringify(nested, null, 2) : '' }
}
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    title="调用链路"
    direction="rtl"
    size="560px"
    class="trace-drawer"
    @update:model-value="close"
  >
    <div class="trace-body">
      <div v-if="loading" class="trace-state tiny muted">加载链路中…</div>

      <div v-else-if="state === 'expired'" class="trace-state">
        <FileWarning :size="22" color="#94a3b8" />
        <div class="small muted mt-8">链路已过期或未生成（链路保留 7 天；历史会话可能已超出期限）</div>
      </div>

      <div v-else-if="state === 'error'" class="trace-state">
        <XCircle :size="22" color="#dc2626" />
        <div class="small muted mt-8">{{ errorMessage }}</div>
      </div>

      <template v-else-if="trace">
        <!-- 顶部摘要 -->
        <div class="trace-summary">
          <div class="trace-summary-row">
            <span class="tiny muted">trace_id</span>
            <span class="mono tiny trace-id-text">{{ trace.trace_id }}</span>
            <button type="button" class="trace-icon-btn" title="复制 trace_id" @click="copyTraceId"><Copy :size="12" /></button>
          </div>
          <div class="trace-summary-meta">
            <el-tag size="small" :type="trace.status === 'success' ? 'success' : trace.status === 'error' ? 'danger' : 'warning'" effect="light">
              {{ statusMeta(trace.status).label }}
            </el-tag>
            <span class="tiny"><Clock3 :size="11" style="vertical-align:-1px" /> 总耗时 {{ fmtMs(trace.total_ms) }}</span>
            <span v-if="trace.intent?.name" class="tiny">意图 {{ trace.intent.name }}<template v-if="trace.intent.confidence != null">（{{ Number(trace.intent.confidence).toFixed(2) }}）</template></span>
            <el-tag v-if="trace.degraded?.length" size="small" type="warning" effect="plain">降级：{{ trace.degraded.join('、') }}</el-tag>
          </div>
          <el-button size="small" type="primary" plain style="width:100%" class="mt-8" @click="copyAll">
            <Copy :size="12" style="margin-right:4px" />一键复制链路
          </el-button>
        </div>

        <!-- 瀑布图时间线 -->
        <div class="trace-timeline">
          <div v-for="{ span, depth } in rows" :key="span.id" class="trace-row-wrap">
            <div class="trace-row" :style="{ paddingLeft: `${depth * 18 + 6}px` }" @click="toggleRow(span.id)">
              <ChevronRight :size="12" class="trace-caret" :class="{ open: expanded.has(span.id) }" />
              <component :is="kindMeta(span.kind).icon" :size="13" class="trace-kind-icon" />
              <span class="trace-name" :title="span.name">{{ span.name }}</span>
              <component :is="statusMeta(span.status).icon" :size="13" :class="['trace-status-icon', statusMeta(span.status).cls]" />
              <span class="trace-duration mono">{{ fmtMs(span.duration_ms) }}</span>
              <span class="trace-bar-track">
                <span class="trace-bar" :class="statusMeta(span.status).cls" :style="barStyle(span)"></span>
              </span>
            </div>
            <div v-if="expanded.has(span.id)" class="trace-attrs" :style="{ marginLeft: `${depth * 18 + 24}px` }">
              <div class="trace-attrs-head">
                <span class="tiny muted">kind: {{ span.kind }} · status: {{ span.status }} · start {{ span.start_ms }}ms</span>
                <button type="button" class="trace-icon-btn" title="复制 attrs" @click.stop="copyAttrs(span)"><Copy :size="11" /></button>
              </div>
              <div v-if="attrsView(span).rows.length" class="trace-attrs-table">
                <div v-for="row in attrsView(span).rows" :key="row[0]" class="trace-attrs-kv">
                  <span class="trace-attrs-key">{{ row[0] }}</span>
                  <span class="trace-attrs-value">{{ row[1] }}</span>
                </div>
              </div>
              <pre v-if="span.kind === 'sql' && span.attrs?.sql" class="trace-sql mono">{{ span.attrs.sql }}</pre>
              <pre v-if="attrsView(span).nestedJson" class="trace-attrs-json mono">{{ attrsView(span).nestedJson }}</pre>
              <div v-if="!hasAttrs(span)" class="tiny muted">该节点无附加属性</div>
            </div>
          </div>
          <div v-if="!rows.length" class="trace-state tiny muted">链路中没有任何节点</div>
        </div>
      </template>

      <div v-else class="trace-state tiny muted">选择一条助手消息查看链路</div>
    </div>
  </el-drawer>
</template>

<style scoped>
.trace-body { padding: 16px 20px 32px; }
.trace-state { display: flex; flex-direction: column; align-items: center; padding: 40px 12px; text-align: center; }
.trace-summary {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--glass-content-bg);
  margin-bottom: 14px;
}
.trace-summary-row { display: flex; align-items: center; gap: 8px; }
.trace-id-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.trace-summary-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-top: 8px; color: var(--text-secondary); }
.trace-icon-btn {
  border: none; background: transparent; padding: 3px; border-radius: 5px;
  color: var(--muted); display: inline-flex; align-items: center; cursor: pointer;
}
.trace-icon-btn:hover { background: rgba(15, 23, 42, 0.08); color: var(--text); }
.trace-timeline { display: flex; flex-direction: column; gap: 2px; }
.trace-row {
  display: flex; align-items: center; gap: 6px;
  padding: 7px 6px; border-radius: 7px; cursor: pointer;
  font-size: 12px;
}
.trace-row:hover { background: rgba(255, 255, 255, 0.7); }
html.reduce-transparency .trace-row:hover { background: #f1f5f9; }
.trace-caret { flex: 0 0 12px; color: var(--muted); transition: transform 140ms ease-out; }
.trace-caret.open { transform: rotate(90deg); }
.trace-kind-icon { flex: 0 0 13px; color: var(--navy-600); }
.trace-name { flex: 0 1 auto; min-width: 60px; max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; color: var(--navy-900); }
.trace-duration { flex: 0 0 64px; text-align: right; font-size: 11px; color: var(--text-secondary); }
.trace-bar-track {
  flex: 1; height: 8px; border-radius: 4px;
  background: rgba(148, 163, 184, 0.18); position: relative; overflow: hidden; min-width: 60px;
}
.trace-bar { position: absolute; top: 0; bottom: 0; border-radius: 4px; background: var(--green); }
.trace-bar.st-error { background: var(--red); }
.trace-bar.st-skipped { background: var(--muted); }
.trace-bar.st-degraded { background: var(--amber); }
.trace-status-icon.st-success { color: var(--green); }
.trace-status-icon.st-error { color: var(--red); }
.trace-status-icon.st-skipped { color: var(--muted); }
.trace-status-icon.st-degraded { color: var(--amber); }
.trace-attrs {
  border-left: 2px solid var(--border);
  padding: 6px 8px 8px 10px;
  margin-bottom: 6px;
  font-size: 11px;
}
.trace-attrs-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 5px; }
.trace-attrs-table { display: flex; flex-direction: column; gap: 2px; margin-bottom: 6px; }
.trace-attrs-kv { display: flex; gap: 8px; line-height: 1.6; }
.trace-attrs-key { flex: 0 0 92px; color: var(--muted); }
.trace-attrs-value { flex: 1; min-width: 0; color: var(--navy-900); word-break: break-all; }
.trace-attrs-json, .trace-sql {
  margin: 4px 0 0; padding: 8px 10px; border-radius: 7px;
  background: rgba(15, 27, 51, 0.86); color: #d8e3f5;
  font-size: 10.5px; line-height: 1.7; overflow-x: auto; white-space: pre-wrap; word-break: break-all;
  max-height: 260px; overflow-y: auto;
}
.trace-sql { color: var(--gold-400); }
.mt-8 { margin-top: 8px; }
</style>
