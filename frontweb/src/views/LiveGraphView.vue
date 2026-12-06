<script setup>
import { ref, computed, onMounted } from 'vue'
import { Search, Share2 } from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store.js'

// 统计：理财顾问、客户经理、风控专员、内部员工、管理员（graph.stats）
// 子图：理财顾问、风控专员、管理员（graph.view）；客户经理与内部员工只有统计权限，不显示查询入口
const canVisualize = computed(() => ['advisor', 'risk', 'admin'].includes(store.role))

const stats = ref(null)
const statsLoading = ref(false)
const statsError = ref('')

const inputId = ref('')
const viz = ref(null)
const vizLoading = ref(false)
const vizError = ref('')
const queriedId = ref('')

const NODE_ORDER = ['Customer', 'Product', 'Industry', 'Market']
const NODE_META = {
  Customer: { color: '#122444', label: '客户' },
  Product: { color: '#c9a84c', label: '产品' },
  Industry: { color: '#7c3aed', label: '行业' },
  Market: { color: '#16a34a', label: '市场' },
  RiskLevel: { color: '#64748b', label: '风险等级' },
  FundManager: { color: '#0e7490', label: '基金经理' },
}
const NODE_LABELS = ['Customer', 'Product', 'RiskLevel', 'Industry', 'Market', 'FundManager']
const REL_TYPES = ['INVESTS_IN', 'BELONGS_TO', 'MANAGED_BY', 'SUITABLE_FOR', 'HAS_RISK_LEVEL', 'LOCATED_IN']
const REL_LABELS = {
  INVESTS_IN: '持有', BELONGS_TO: '属于行业', MANAGED_BY: '管理人',
  SUITABLE_FOR: '适当性', HAS_RISK_LEVEL: '风险等级', LOCATED_IN: '所在市场',
}

function failText(res) {
  return `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`
}

async function loadStats() {
  if (statsLoading.value) return
  statsLoading.value = true
  statsError.value = ''
  const res = await api.graphStats()
  statsLoading.value = false
  if (res.code !== 200) { stats.value = null; statsError.value = failText(res); return }
  stats.value = res.data
}

const nodeRows = computed(() => NODE_LABELS.map((name) => ({ name, label: NODE_META[name].label, count: stats.value?.nodes?.[name] ?? 0, color: NODE_META[name].color })))
const relRows = computed(() => REL_TYPES.map((name) => ({ name, label: REL_LABELS[name] || name, count: stats.value?.relationships?.[name] ?? 0 })))

let vizRequest = 0
async function visualize() {
  const id = inputId.value.trim()
  if (!/^\d+$/.test(id)) {
    vizError.value = '请输入有效的客户 ID（数字）；服务端将检查客户归属。'
    return
  }
  const current = ++vizRequest
  vizLoading.value = true
  vizError.value = ''
  viz.value = null
  const res = await api.graphVisualization(id)
  if (current !== vizRequest) return
  vizLoading.value = false
  if (res.code !== 200) { vizError.value = failText(res); return }
  viz.value = res.data
  queriedId.value = id
}

// 分层布局：客户 → 产品 → 行业 → 市场，每层一列，自上而下排开。不引入图形库。
const layout = computed(() => {
  if (!viz.value) return null
  const nodes = viz.value.nodes || []
  const edges = viz.value.edges || []
  const layers = NODE_ORDER.map((type) => nodes.filter((n) => n.type === type)).filter((l) => l.length)
  const extra = nodes.filter((n) => !NODE_ORDER.includes(n.type))
  if (extra.length) layers.push(extra)
  const colWidth = 220
  const rowHeight = 68
  const maxRows = Math.max(...layers.map((l) => l.length), 1)
  const width = Math.max(layers.length * colWidth + 40, 420)
  const height = maxRows * rowHeight + 60
  const pos = {}
  layers.forEach((layer, li) => {
    const x = 90 + li * colWidth
    const offsetY = ((maxRows - layer.length) * rowHeight) / 2 + 40
    layer.forEach((n, ni) => {
      pos[n.id] = { x, y: offsetY + ni * rowHeight, node: n }
    })
  })
  const lines = edges.map((e) => {
    const s = pos[e.source]
    const t = pos[e.target]
    return s && t ? { ...e, x1: s.x, y1: s.y, x2: t.x, y2: t.y } : null
  }).filter(Boolean)
  return { width, height, lines, circles: Object.values(pos) }
})

function truncate(text, len = 14) {
  const s = String(text || '')
  return s.length > len ? s.slice(0, len) + '…' : s
}
function edgeColor(type) {
  return { INVESTS_IN: '#94a3b8', BELONGS_TO: '#c4b5fd', LOCATED_IN: '#86efac' }[type] || '#cbd5e1'
}
onMounted(loadStats)
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">知识图谱</span></template>
      <template #extra><el-text type="info" size="small">节点与关系统计、客户四层子图（客户 → 产品 → 行业 → 市场）均由图库返回。</el-text></template>
    </el-page-header>

    <el-card class="mb-16" v-loading="statsLoading">
      <template #header><div class="between wrap">
        <h2 class="row small strong">图谱统计<template v-if="stats"> · 节点 {{ stats.total_nodes }} · 关系 {{ stats.total_relationships }}</template></h2>
        <el-button size="small" :loading="statsLoading" @click="loadStats">刷新</el-button>
      </div></template>
      <el-alert v-if="statsError" type="error" :title="statsError" :closable="false" show-icon />
      <template v-else-if="stats">
        <div class="stat-grid">
          <div v-for="row in nodeRows" :key="row.name" class="stat-cell">
            <span class="dot-lg" :style="{ background: row.color }"></span>
            <div><div class="tiny muted">{{ row.label }} · {{ row.name }}</div><div class="strong num">{{ row.count }}</div></div>
          </div>
        </div>
        <el-divider style="margin:12px 0" />
        <div class="row" style="gap:8px;flex-wrap:wrap">
          <el-tag v-for="row in relRows" :key="row.name" size="small" effect="plain">{{ row.label }} {{ row.name }} · {{ row.count }}</el-tag>
        </div>
      </template>
    </el-card>

    <el-card>
      <template #header><h2 class="row small strong">客户四层子图</h2></template>
      <template v-if="canVisualize">
        <el-form class="row mb-16" inline @submit.prevent="visualize">
          <el-input
            v-model="inputId"
            placeholder="输入客户 ID（数字）"
            aria-label="图谱客户ID"
            style="width: 220px"
            clearable
            @keyup.enter="visualize"
          />
          <el-button type="primary" native-type="submit" :loading="vizLoading">
            <Search v-if="!vizLoading" :size="14" style="margin-right:4px" />查询子图
          </el-button>
        </el-form>
        <el-alert v-if="vizError" class="mb-16" type="error" :title="vizError" :closable="false" show-icon />
        <el-empty v-if="!viz && !vizError && !vizLoading" description="输入客户 ID 后绘制子图" :image-size="64" />
        <template v-if="layout">
          <div class="tiny muted mb-12">客户 {{ queriedId }} 的四层子图：{{ viz.nodes.length }} 个节点 · {{ viz.edges.length }} 条关系；边上的数字为产品属于行业的权重。</div>
          <div class="graph-scroll">
            <svg :width="layout.width" :height="layout.height" :viewBox="`0 0 ${layout.width} ${layout.height}`" role="img" aria-label="客户图谱子图">
              <line
                v-for="(e, i) in layout.lines" :key="i"
                :x1="e.x1" :y1="e.y1" :x2="e.x2" :y2="e.y2"
                :stroke="edgeColor(e.type)" stroke-width="1.5"
              />
              <text
                v-for="(e, i) in layout.lines.filter((x) => x.weight != null)" :key="'w' + i"
                :x="(e.x1 + e.x2) / 2" :y="(e.y1 + e.y2) / 2 - 4"
                font-size="10" fill="#7c3aed" text-anchor="middle"
              >{{ e.weight }}</text>
              <g v-for="c in layout.circles" :key="c.node.id">
                <circle :cx="c.x" :cy="c.y" :r="c.node.type === 'Customer' ? 24 : 18" :fill="(NODE_META[c.node.type] || {}).color || '#64748b'" opacity="0.92" />
                <text :x="c.x" :y="c.y + 3" font-size="10" fill="#fff" text-anchor="middle">{{ (NODE_META[c.node.type] || {}).label || c.node.type }}</text>
                <text :x="c.x" :y="c.y + (c.node.type === 'Customer' ? 40 : 33)" font-size="11" fill="#334155" text-anchor="middle" :title="c.node.label">{{ truncate(c.node.label) }}</text>
              </g>
            </svg>
          </div>
        </template>
      </template>
      <el-alert v-else type="info" :closable="false" show-icon title="当前角色（客户经理、内部员工）只有图谱统计权限；客户子图查询（graph.view）面向理财顾问、风控专员和管理员。" />
    </el-card>

    <el-card class="mt-16">
      <template #header><h2 class="row small strong"><Share2 :size="15" /> 图例</h2></template>
      <div class="row" style="gap:12px;flex-wrap:wrap">
        <span v-for="(meta, type) in NODE_META" :key="type" class="row tiny" style="gap:5px">
          <span class="dot-lg" :style="{ background: meta.color, width: '10px', height: '10px' }"></span>{{ meta.label }} {{ type }}
        </span>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.stat-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 10px; }
.stat-cell { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; }
.dot-lg { width: 14px; height: 14px; border-radius: 50%; flex: 0 0 auto; display: inline-block; }
.num { font-variant-numeric: tabular-nums; }
.graph-scroll { overflow-x: auto; border: 1px solid var(--border); border-radius: 8px; background: #fafbff; }
.mono { font-family: monospace; }
</style>
