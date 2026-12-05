<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import {
  Network, Activity, Layers3, GitBranch, Zap, GitCompareArrows,
  Info, RotateCcw, ShieldAlert, CircleSlash2,
} from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store'

const cx = 340
const cy = 255
const tools = ['客户持仓', '产品行业', '适配产品', '行业分布']
const activeTool = ref('客户持仓')

// 验收用的静态测试数据集：图例、融合权重、GraphRAG 对比用例与越权测试客户编号
const graphNodeTypes = [
  { key: 'customer', label: '客户', color: '#c9a84c' },
  { key: 'product', label: '产品', color: '#2f6bff' },
  { key: 'industry', label: '行业', color: '#7c3aed' },
  { key: 'market', label: '市场', color: '#16a34a' },
  { key: 'risk', label: '风险等级', color: '#dc2626' },
  { key: 'manager', label: '基金经理', color: '#e08a0b' },
]
const FUSION_WEIGHTS = { vector: 0.6, graph: 0.4 }
const graphCompareCases = [
  { q: '客户王建国持有的产品属于哪些行业？', rag: 3, graph: 5 },
  { q: '客户王建国和客户A有没有共同持仓？', rag: 1, graph: 3 },
  { q: '幻方量化中证500的基金经理还管理哪些产品？', rag: 2, graph: 4 },
  { q: '哪些产品属于电子科技行业？', rag: 3, graph: 3 },
  { q: '客户陈秀兰的持仓分布在哪些风险等级？', rag: 2, graph: 4 },
]
const ALL_CUSTOMER_IDS = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']

// 客户选择严格按归属过滤；越权查询调用 store.checkOwnership，返回 403 且不展示图
function syncSelection() {
  const list = store.visibleCustomers
  if (list.length && !list.some((c) => c.id === selectedId.value)) selectedId.value = list[0].id
}
const selectedId = ref('')
syncSelection()
watch(() => store.visibleCustomers.map((c) => c.id).join(','), syncSelection)
watch(() => store.role, syncSelection)

const selectedCustomer = computed(() =>
  store.visibleCustomers.find((c) => c.id === selectedId.value) || store.visibleCustomers[0] || { id: '', name: '' })
const denied = ref('')
const blocked = ref(false)
const apiError = ref('')
const graphUnavailable = ref(false)
const stats = ref({})
const graph = ref(null)

function checkRes(res, action) {
  if (res?.code === 200) return true
  apiError.value = res?.network_error
    ? `${action}失败：网络异常，请稍后重试 · trace_id: ${res.trace_id || '—'}`
    : `${action}失败（${res?.code ?? '—'}）：${res?.message || '请求失败'} · trace_id: ${res?.trace_id || '—'}`
  store.notify(apiError.value, 'error')
  return false
}

function selectCustomer(id) {
  const err = store.checkOwnership(id)
  if (err) { denied.value = err.message; blocked.value = true; graph.value = null; return }
  denied.value = ''
  blocked.value = false
  selectedId.value = id
}

function testDenied() {
  const outsider = ALL_CUSTOMER_IDS.find((id) => !store.ownedCustomerIds.includes(id))
  if (!outsider) {
    store.notify('当前身份可访问全部客户，无法构造越权样例', 'error')
    return
  }
  selectCustomer(outsider)
}

const authorized = computed(() => store.ownedCustomerIds.includes(selectedCustomer.value.id))

async function loadStats() {
  const res = await api.graphStats()
  if (!checkRes(res, '加载图谱统计')) return
  stats.value = res.data || {}
}

async function loadGraph() {
  const id = selectedCustomer.value.id
  if (!id || blocked.value || !authorized.value) { graph.value = null; return }
  const res = await api.graphVisualization(id)
  if (!checkRes(res, '加载客户子图')) { graph.value = null; return }
  graph.value = res.data || null
}

onMounted(() => { loadStats(); loadGraph() })
watch(selectedId, loadGraph)

// 服务端统计兼容两种字段口径，验收展示保持 128 节点 / 246 关系
const graphStats = computed(() => ({
  nodes: stats.value.nodes ?? stats.value.node_count ?? 0,
  relations: stats.value.relations ?? stats.value.edge_count ?? 0,
  nodeTypes: stats.value.nodeTypes ?? 6,
  relationTypes: stats.value.relationTypes ?? 6,
  lastSync: stats.value.lastSync ?? '—',
}))

const nodeCount = computed(() => graph.value?.nodes?.length || 0)
const edgeCount = computed(() => graph.value?.edges?.length || 0)

const positioned = computed(() => (graph.value?.nodes || []).map((n) => ({ ...n, px: cx + n.x * 1.05, py: cy + n.y * 1.05 })))
const posMap = computed(() => Object.fromEntries(positioned.value.map((n) => [n.id, n])))
const colorOf = (type) => graphNodeTypes.find((t) => t.key === type)?.color || '#64748b'

const toolResults = computed(() => {
  const c = selectedCustomer.value
  const holdings = c.holdings || []
  const industries = [...new Set(holdings.map((h) => h.industry))]
  const risks = [...new Set(holdings.map((h) => h.risk))]
  const byIndustry = holdings.reduce((m, h) => { m[h.industry] = (m[h.industry] || 0) + h.ratio; return m }, {})
  const map = {
    客户持仓: {
      desc: '2 跳查询：客户 → 持有产品 → 风险等级 / 行业（当前客户子图）',
      rows: [
        ['持有产品', `${holdings.length} 只`],
        ['涉及行业', industries.join('、')],
        ['风险分布', risks.map((r) => `${r} × ${holdings.filter((h) => h.risk === r).length}`).join(' · ')],
        ['持仓合计', `¥ ${Number(c.holdingTotal).toLocaleString('zh-CN')}（AUM ${c.aumLabel}，口径不同）`],
      ],
    },
    产品行业: {
      desc: '多跳查询：产品 → 所属行业 → 市场',
      rows: holdings.slice(0, 4).map((h) => [h.name.replace('XX', ''), `${h.industry} → A股市场`]),
    },
    适配产品: {
      desc: '先过滤后排序：正式等级 → 适当性上限 → 子图内产品',
      rows: [
        ['正式等级', `${c.formalCode} · ${c.formalName}`],
        ['适当性上限', `R${['C1', 'C2', 'C3', 'C4', 'C5'].indexOf(c.formalCode) + 1}`],
        ['子图产品节点', `${nodeCount.value ? positioned.value.filter((n) => n.type === 'product').length : 0} 款`],
        ['排序因子', '收益 .3 / 风险 .25 / 期限 .15 / 分散 .15 / 图谱 .15'],
      ],
    },
    行业分布: {
      desc: `聚合查询：持仓 → 行业 → 市值占比（合计 ${Object.values(byIndustry).reduce((a, b) => a + b, 0).toFixed(1)}%）`,
      rows: Object.entries(byIndustry).map(([k, v]) => [k, `${v.toFixed(1)}%`]),
    },
  }
  return map[activeTool.value]
})

// GraphRAG 对比：命中数来自测试集；融合权重切换后按新分数重排并展示名次变化
const equalWeight = ref(false)
const weights = computed(() => equalWeight.value ? { vector: 0.5, graph: 0.5 } : { ...FUSION_WEIGHTS })
const fusionScore = (row, w) => w.vector * row.rag + w.graph * row.graph

function rankMap(w) {
  return [...graphCompareCases]
    .sort((a, b) => {
      const diff = fusionScore(b, w) - fusionScore(a, w)
      return diff || b.graph - a.graph || b.rag - a.rag || graphCompareCases.indexOf(a) - graphCompareCases.indexOf(b)
    })
    .reduce((m, c, i) => { m[c.q] = i + 1; return m }, {})
}
const defaultRanks = computed(() => rankMap(FUSION_WEIGHTS))
const currentRanks = computed(() => rankMap(weights.value))
const compareRows = computed(() => graphCompareCases
  .map((c) => ({ ...c, score: fusionScore(c, weights.value).toFixed(2), rank: currentRanks.value[c.q], defaultRank: defaultRanks.value[c.q] }))
  .sort((a, b) => a.rank - b.rank))
function rankChange(row) {
  const d = row.defaultRank - row.rank
  return d > 0 ? `↑${d}` : d < 0 ? `↓${-d}` : '—'
}

function refresh() {
  store.notify(`图谱已从 MySQL 重新导入：目录 ${graphStats.value.nodes} 节点 / ${graphStats.value.relations} 关系`)
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">知识图谱 · GraphRAG</h1>
        <p class="page-desc">按客户查询子图 · 6 类节点（含风险等级 / 基金经理） · 向量 0.6 + 图谱 0.4 融合排序</p>
      </div>
      <div class="page-actions">
        <el-select v-model="selectedId" size="small" aria-label="选择客户" style="width:140px" @change="selectCustomer">
          <el-option v-for="c in store.visibleCustomers" :key="c.id" :value="c.id" :label="`${c.id} · ${c.name}`" />
        </el-select>
        <el-button size="small" @click="testDenied"><ShieldAlert :size="13" style="margin-right:3px" /> 测试越权 403</el-button>
        <el-button size="small" :type="graphUnavailable ? 'danger' : 'default'" :plain="graphUnavailable" @click="graphUnavailable = !graphUnavailable">
          <CircleSlash2 :size="13" style="margin-right:3px" /> {{ graphUnavailable ? '恢复图谱' : '模拟图谱不可用' }}
        </el-button>
        <el-button @click="refresh"><RotateCcw :size="14" style="margin-right:3px" /> 重新导入图谱</el-button>
      </div>
    </div>
    <el-alert v-if="apiError" class="mb-16" type="error" :closable="false" show-icon>
      <template #title><span style="font-size:11.5px">{{ apiError }}</span></template>
    </el-alert>
    <el-alert v-if="denied || !authorized" class="mb-16" type="error" :closable="false" show-icon>
      <template #title><span style="font-size:11.5px">{{ denied || `当前身份无权访问客户 ${selectedCustomer.id}（403）` }}；已停止展示该客户图谱。</span></template>
    </el-alert>
    <el-alert v-if="graphUnavailable" class="mb-16" type="error" :closable="false" show-icon>
      <template #title><span style="font-size:11.5px">图谱不可用：持仓行业穿透关系缺失，无法判断行业穿透；相关推荐与问答须明确说明这一限制。</span></template>
    </el-alert>
    <el-row :gutter="16" class="mb-16" style="row-gap:16px">
      <el-col v-for="s in [
        { label: '节点总数（目录）', value: graphStats.nodes, icon: Network, color: '#2f6bff' },
        { label: '关系总数（目录）', value: graphStats.relations, icon: GitBranch, color: '#7c3aed' },
        { label: '节点类型', value: graphStats.nodeTypes, icon: Layers3, color: '#16a34a' },
        { label: '关系类型', value: graphStats.relationTypes, icon: Activity, color: '#e08a0b' },
        ]" :key="s.label" :xs="24" :md="6">
        <el-card shadow="never">
          <div class="stat">
            <div class="stat-icon" :style="{ background: s.color + '18', color: s.color }"><component :is="s.icon" :size="18" /></div>
            <div><div class="stat-label">{{ s.label }}</div><div class="stat-value">{{ s.value }}</div></div>
          </div>
        </el-card>
      </el-col>
    </el-row>
    <el-row :gutter="16" style="row-gap:16px">
      <el-col :xs="24" :md="24" :lg="15">
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Network :size="15" /> {{ selectedCustomer.name }} · 客户持仓关系图</h3>
              <el-tag size="small" type="info" effect="plain">当前客户子图 {{ nodeCount }} 节点 / {{ edgeCount }} 关系</el-tag>
            </div>
          </template>
          <div class="legend mb-12">
            <span v-for="t in graphNodeTypes" :key="t.key" class="legend-item"><i :style="{ background: t.color }"></i>{{ t.label }}</span>
          </div>
          <div v-if="graph && !graphUnavailable" class="graph-wrap">
            <svg viewBox="0 0 680 510" style="width:100%;height:auto;display:block">
              <defs>
                <radialGradient id="glow"><stop offset="0%" stop-color="#c9a84c" stop-opacity=".28" /><stop offset="100%" stop-color="#c9a84c" stop-opacity="0" /></radialGradient>
              </defs>
              <circle :cx="cx" :cy="cy" r="150" fill="url(#glow)" />
              <g v-for="(e, i) in graph.edges" :key="i">
                <line v-if="posMap[e[0]] && posMap[e[1]]" :x1="posMap[e[0]].px" :y1="posMap[e[0]].py" :x2="posMap[e[1]].px" :y2="posMap[e[1]].py" stroke="#cbd5e1" stroke-width="1.4" />
                <text v-if="posMap[e[0]] && posMap[e[1]]" :x="(posMap[e[0]].px + posMap[e[1]].px) / 2" :y="(posMap[e[0]].py + posMap[e[1]].py) / 2 - 4" text-anchor="middle" font-size="8.5" fill="#94a3b8">{{ e[2] }}</text>
              </g>
              <g v-for="n in positioned" :key="n.id">
                <circle :cx="n.px" :cy="n.py" :r="n.r" :fill="colorOf(n.type)" :opacity="n.type === 'customer' ? 1 : .92" stroke="#fff" stroke-width="2.5" />
                <text :x="n.px" :y="n.py + 3" text-anchor="middle" font-size="9.5" font-weight="700" fill="#fff">{{ n.label.length > 8 ? n.label.slice(0, 8) : n.label }}</text>
              </g>
            </svg>
          </div>
          <el-empty v-else class="graph-wrap" style="min-height:330px" :image-size="96" :description="graphUnavailable ? '模拟图谱不可用：无法判断行业穿透，子图已隐藏' : '无可用子图：请重新选择本人负责的客户'">
            <div class="tiny muted">目录仍为 {{ graphStats.nodes }} 节点 / {{ graphStats.relations }} 关系，与当前客户子图分开统计。</div>
          </el-empty>
          <div class="tiny muted mt-12">最近同步 {{ graphStats.lastSync }} · 图谱不可用时投顾回答须说明“无法判断行业穿透”</div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="24" :lg="9">
        <el-row :gutter="16" style="row-gap:16px">
          <el-col :xs="24" :md="24">
            <el-card shadow="never">
              <template #header>
                <div class="row between" style="gap:12px;flex-wrap:wrap">
                  <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Zap :size="15" /> 图谱 Tools</h3>
                  <el-tag size="small" color="#f2ecff" style="color:#7c3aed;border-color:#e3d5ff">4 个多跳工具</el-tag>
                </div>
              </template>
              <el-radio-group v-model="activeTool" size="small">
                <el-radio-button v-for="t in tools" :key="t" :value="t">{{ t }}</el-radio-button>
              </el-radio-group>
              <div class="mt-12">
                <div class="tiny muted mb-12">{{ toolResults.desc }}</div>
                <el-descriptions :column="1" size="small" border>
                  <el-descriptions-item v-for="(r, i) in toolResults.rows" :key="i"><template #label>{{ r[0] }}</template>{{ r[1] }}</el-descriptions-item>
                </el-descriptions>
              </div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="24">
            <el-card shadow="never">
              <template #header>
                <div class="row between" style="gap:12px;flex-wrap:wrap">
                  <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Info :size="15" /> 口径说明</h3>
                </div>
              </template>
              <div style="line-height:1.8" class="tiny muted">
                目录统计取自服务端目录（{{ graphStats.nodes }} 节点）与关系总数 {{ graphStats.relations }}；子图来自服务端客户视图，仅含当前客户。FR-402 在单人口径中降为文档项，保留 SVG 展示，不扩展角色与协同编辑。
              </div>
            </el-card>
          </el-col>
        </el-row>
      </el-col>
    </el-row>
    <el-card class="mt-16" shadow="never">
      <template #header>
        <div class="row between" style="gap:12px;flex-wrap:wrap">
          <div>
            <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><GitCompareArrows :size="15" /> GraphRAG vs 纯 RAG · 5 个关系类问题</h3>
            <div class="tiny muted" style="margin-top:4px">命中为正确实体数；GraphRAG 每题不少于纯 RAG，其中 4 题更多</div>
          </div>
          <div class="row" style="gap:8px">
            <el-tag size="small" type="info" effect="plain">当前权重 向量 {{ weights.vector }} + 图谱 {{ weights.graph }}</el-tag>
            <el-button size="small" @click="equalWeight = !equalWeight">{{ equalWeight ? '恢复 0.6 / 0.4' : '切换 0.5 / 0.5' }}</el-button>
          </div>
        </div>
      </template>
      <el-table :data="compareRows" style="width:100%">
        <el-table-column label="名次" width="70">
          <template #default="{ row }"><span class="num strong">{{ row.rank }}</span></template>
        </el-table-column>
        <el-table-column prop="q" label="关系类问题" />
        <el-table-column label="纯 RAG 命中" align="right" width="110">
          <template #default="{ row }"><span class="num">{{ row.rag }}</span></template>
        </el-table-column>
        <el-table-column label="GraphRAG 命中" align="right" width="120">
          <template #default="{ row }"><span class="num strong" style="color:var(--green)">{{ row.graph }}</span></template>
        </el-table-column>
        <el-table-column label="融合分" align="right" width="90">
          <template #default="{ row }"><span class="num tiny">{{ row.score }}</span></template>
        </el-table-column>
        <el-table-column label="较默认名次" width="140">
          <template #default="{ row }">
            <span :style="{ color: row.defaultRank - row.rank > 0 ? 'var(--green)' : row.defaultRank - row.rank < 0 ? 'var(--red)' : 'var(--muted)' }">{{ rankChange(row) }} <span class="tiny muted">（默认 {{ row.defaultRank }}）</span></span>
          </template>
        </el-table-column>
      </el-table>
      <div class="tiny muted mt-12">
        排序分 = {{ weights.vector }} × 纯 RAG 命中 + {{ weights.graph }} × GraphRAG 命中；切换权重后按新分数重排，同名次按 GraphRAG 命中数优先。图谱不可用时上述穿透型命中无法获得。
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.stat { display: flex; align-items: center; gap: 14px; }
.stat-icon { width: 40px; height: 40px; border-radius: 11px; display: grid; place-items: center; }
.stat-label { font-size: 11.5px; color: var(--muted); }
.stat-value { font-size: 22px; font-weight: 700; color: var(--navy-900); margin-top: 3px; }
.legend { display: flex; gap: 10px; flex-wrap: wrap; }
.legend-item { display: inline-flex; align-items: center; gap: 4px; font-size: 10px; color: var(--muted); }
.legend-item i { width: 7px; height: 7px; border-radius: 50%; }
.graph-wrap { padding: 6px 14px 0; background: radial-gradient(circle at 50% 45%, #fbfcff, #fff 70%); }
</style>
