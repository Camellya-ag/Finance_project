<script setup>
import { computed, onMounted, ref } from 'vue'
import {
  BookOpen, Search, Upload, Trash2, FileText, Database, Layers3,
  CircleCheck, CircleAlert, X, ShieldCheck, RefreshCw, Eye, ArrowRightLeft,
  Archive, Clock3,
} from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store'
import { TODAY } from '../utils/common'

const docs = ref([])
const searchResults = ref([])
const keyword = ref('')
const searched = ref(false)
const collectionFilter = ref('全部')
const statusFilter = ref('全部')
const showUpload = ref(false)
const pendingDelete = ref(null)
const customerIdentity = ref(false)
const recalcResult = ref(null)
const apiError = ref('')
const uploadForm = ref({ name: '', collection: 'FAQ 知识库', audience: '公开' })

// 统一错误展示：业务失败显示 message + trace_id；网络异常单独提示；401 由 API 层处理，页面不重复跳转
function checkRes(res, action) {
  if (res?.code === 200) return true
  apiError.value = res?.network_error
    ? `${action}失败：网络异常，请稍后重试 · trace_id: ${res.trace_id || '—'}`
    : `${action}失败（${res?.code ?? '—'}）：${res?.message || '请求失败'} · trace_id: ${res?.trace_id || '—'}`
  store.notify(apiError.value, 'error')
  return false
}

async function loadDocs() {
  const res = await api.knowledgeList()
  if (!checkRes(res, '加载知识库')) return
  const data = res.data || {}
  docs.value = Array.isArray(data.items) ? data.items : (Array.isArray(data) ? data : [])
}
onMounted(loadDocs)

// DR-05 的 7 份主资料；KD008 内部新人指南、KD009 演示新增单独展示，不计入集合块数
const DR05_IDS = ['KD001', 'KD002', 'KD003', 'KD004', 'KD005', 'KD006', 'KD007']
// 向量集合元信息；切片数由服务端返回的文档列表汇总，保持 FAQ 39 / 产品 101 / 政策 123 口径
const COLLECTION_META = [
  { name: 'FAQ 知识库', code: 'fin_faq_collection', index: 'HNSW', threshold: 0.75, status: '健康' },
  { name: '产品知识库', code: 'fin_product_collection', index: 'IVF_FLAT', threshold: 0.7, status: '健康' },
  { name: '政策知识库', code: 'fin_policy_collection', index: 'IVF_FLAT', threshold: 0.7, status: '健康' },
]
const collections = computed(() => COLLECTION_META.map((c) => ({
  ...c,
  count: docs.value
    .filter((d) => DR05_IDS.includes(d.id) && d.collection === c.name && d.status !== '过期')
    .reduce((s, d) => s + (Number(d.chunks) || 0), 0),
})))

const filteredDocs = computed(() => docs.value.filter((d) =>
  (collectionFilter.value === '全部' || d.collection === collectionFilter.value) &&
  (statusFilter.value === '全部' || d.status === statusFilter.value)))

const archivedDocs = computed(() => docs.value.filter((d) => d.status === '过期'))
const isExpiredDate = (v) => Boolean(v) && v < TODAY

const stats = computed(() => [
  { label: '知识文档', value: docs.value.length, icon: FileText, color: '#2f6bff' },
  { label: '有效切片', value: docs.value.filter((d) => d.status === '已发布').reduce((s, d) => s + (Number(d.chunks) || 0), 0), icon: Layers3, color: '#7c3aed' },
  { label: '向量集合', value: collections.value.length, icon: Database, color: '#16a34a' },
  { label: '待发布', value: docs.value.filter((d) => d.status === '待发布').length, icon: CircleAlert, color: '#e08a0b' },
])

// 检索结果：只展示服务端返回且通过 OQ-10 阈值、版本仍有效的切片；客户身份隔离内部资料
const visibleResults = computed(() => {
  if (!searched.value) return []
  return searchResults.value.filter((r) => {
    const doc = docs.value.find((d) => d.name === r.source || d.id === r.id)
    if (!doc || doc.status !== '已发布' || doc.version !== r.version) return false
    if (customerIdentity.value && r.audience === '内部') return false
    const col = collections.value.find((c) => c.name === doc.collection)
    return r.score >= (col?.threshold ?? 0.7)
  })
})
const hiddenInternal = computed(() => searchResults.value.filter((r) => {
  const doc = docs.value.find((d) => d.name === r.source || d.id === r.id)
  return customerIdentity.value && r.audience === '内部' && doc && doc.status === '已发布' && doc.version === r.version
}).length)

async function doSearch() {
  const q = keyword.value.trim()
  if (!q) return
  apiError.value = ''
  const res = await api.knowledgeSearch({
    query: q,
    collection: collectionFilter.value === '全部' ? undefined : collectionFilter.value,
    top_k: 5,
  })
  const ok = checkRes(res, '知识检索')
  // 1002（检索无结果）也属于业务失败提示，但保留空结果展示
  if (!ok && res?.code !== 1002) return
  searchResults.value = ok ? (res.data?.results || []).map((r) => {
    const doc = docs.value.find((d) => d.name === r.title || d.id === r.id || d.name === r.source)
    return {
      ...r,
      name: r.name || r.title || doc?.name || '',
      source: r.source || r.title || doc?.name || '',
      version: r.version || doc?.version || 'v1',
      audience: r.audience || doc?.audience || '公开',
      snippet: r.snippet || r.content || '来自服务端知识库切片的召回结果。',
    }
  }) : []
  searched.value = true
  store.notify(customerIdentity.value
    ? `以客户身份检索：召回 ${visibleResults.value.length} 条，${hiddenInternal.value} 条内部资料已隔离`
    : `检索完成：召回 ${visibleResults.value.length} 条切片（仅已发布且版本有效）`)
}

function toggleStatus(doc) {
  doc.status = doc.status === '已发布' ? '已下线' : '已发布'
  store.notify(`${doc.name} 已${doc.status === '已发布' ? '发布，新版切片生效，旧版切片不再被召回' : '下线'}`)
}

// 版本切换后旧版切片不再被召回（visibleResults 按当前 doc.version 过滤）
function switchVersion(doc) {
  const parts = doc.version.replace(/^v/, '').split('.')
  parts[parts.length - 1] = String(Number(parts[parts.length - 1]) + 1)
  const next = `v${parts.join('.')}`
  const old = doc.version
  doc.version = next
  doc.status = '已发布'
  store.notify(`${doc.name}：${old} → ${next}，旧版切片已从召回结果移除`)
}

// 删除不物理移除：状态过期、向量数归零、原文归档
async function confirmDelete() {
  const d = pendingDelete.value
  if (!d) return
  const res = await api.knowledgeDelete(d.id)
  if (!checkRes(res, '删除文档')) return
  d.status = '过期'
  d.vectors = 0
  d.archivedPath = `archive/knowledge/2026-12/${d.name}`
  d.deletedAt = TODAY
  pendingDelete.value = null
  store.notify(`${d.name} 已删除：状态过期 · 向量数 0 · 原文归档至 ${d.archivedPath}`)
}

// 上传统一走 multipart/form-data：请求头与编码全部交给 API 层处理
async function submitUpload() {
  if (!uploadForm.value.name.trim()) {
    store.notify('请填写文档名称', 'error')
    return
  }
  const formData = new FormData()
  formData.append('title', uploadForm.value.name.trim())
  formData.append('collection', uploadForm.value.collection)
  formData.append('audience', uploadForm.value.audience)
  formData.append('file', new Blob([uploadForm.value.name.trim()], { type: 'text/plain' }), uploadForm.value.name.trim())
  const res = await api.knowledgeUpload(formData)
  if (!checkRes(res, '上传文档')) return
  showUpload.value = false
  uploadForm.value = { name: '', collection: 'FAQ 知识库', audience: '公开' }
  store.notify('文档已入库并切片，发布后新版切片生效')
  await loadDocs()
}

async function recalculate() {
  if (store.role !== 'admin') {
    store.notify('仅管理员可触发置信度重算（403）', 'error')
    return
  }
  const res = await api.recalculateConfidence()
  if (!checkRes(res, '置信度重算')) return
  const n = docs.value.filter((d) => d.status !== '过期').reduce((s, d) => s + (Number(d.chunks) || 0), 0)
  const expiredTags = store.visibleCustomers.filter((c) => isExpiredDate(c.validUntil)).flatMap((c) =>
    (c.tags || []).map((t) => ({ customer: c.name, label: t.label, source: t.source, confidence: t.confidence, validUntil: c.validUntil })))
  recalcResult.value = { n, m: expiredTags.length, expiredTags, at: TODAY }
  store.publishEvent('knowledge_update', { doc_count: docs.value.length, recalculated: n, expired: expiredTags.length, source: 'admin_recalc' })
  store.notify(`重算完成：重算 ${n} 条、标记过期 ${expiredTags.length} 条`)
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">知识库管理</h1>
        <p class="page-desc">7 份 DR-05 主资料 · 上传 / 列表 / 删除 / 检索 / 版本切换 / 访问范围隔离（G16 / G28）</p>
      </div>
      <div class="page-actions">
        <span class="tag tag-green"><ShieldCheck :size="12" /> 管理员</span>
        <button class="btn" @click="recalculate"><RefreshCw :size="14" /> 触发置信度重算</button>
        <button class="btn btn-primary" @click="showUpload = true"><Upload :size="14" /> 上传文档</button>
      </div>
    </div>

    <div v-if="apiError" class="notice red mb-16" style="font-size:11.5px">{{ apiError }}</div>

    <div class="grid grid-4 mb-16">
      <div v-for="s in stats" :key="s.label" class="card stat">
        <div class="stat-icon" :style="{ background: s.color + '18', color: s.color }"><component :is="s.icon" :size="18" /></div>
        <div><div class="stat-label">{{ s.label }}</div><div class="stat-value">{{ s.value }}</div></div>
      </div>
    </div>

    <div class="grid mb-16" style="grid-template-columns: minmax(0,1fr) minmax(0,1fr);gap:16px">
      <section class="card">
        <div class="card-head"><h3 class="card-title"><Database :size="15" /> 向量集合</h3><span class="tag tag-gray">由当前文档列表计算</span></div>
        <div style="padding:14px 20px 20px">
          <div v-for="c in collections" :key="c.code" class="collection">
            <div class="row between"><b class="small">{{ c.name }}</b><span class="tag tag-green"><CircleCheck :size="11" /> {{ c.status }}</span></div>
            <div class="tiny muted mt-8">{{ c.code }} · {{ c.index }} · TopK {{ c.name.includes('FAQ') ? 3 : 5 }} · 阈值 {{ c.threshold }}（OQ-10）</div>
            <div class="progress mt-8"><i :style="{ width: Math.min(c.count / 130 * 100, 100) + '%' }"></i></div>
            <div class="tiny muted mt-8">{{ c.count }} 条切片</div>
          </div>
          <div class="tiny muted mt-12">计数口径：DR-05 7 份主资料（FAQ 39 / 产品 101 / 政策 123）；KD008 内部新人指南与 KD009 演示新增单独展示，不计入块数。删除后过期文档的块数从集合中移除。</div>
        </div>
      </section>

      <section class="card">
        <div class="card-head"><h3 class="card-title"><Search :size="15" /> 检索验证</h3><span class="tag tag-blue">RAG 召回测试</span></div>
        <div style="padding:16px 20px 20px">
          <div class="search-row">
            <input v-model="keyword" placeholder="输入问题，例如：基金申购后多久确认" @keyup.enter="doSearch" />
            <button class="btn btn-primary" @click="doSearch"><Search :size="14" /> 检索</button>
          </div>
          <label class="row mt-12" style="gap:6px;cursor:pointer">
            <input v-model="customerIdentity" type="checkbox" />
            <span class="small">以客户身份检索（演示）</span>
            <span class="tag tag-amber">内部资料隔离</span>
          </label>
          <div class="notice gold mt-12" style="font-size:11px;padding:9px 11px">
            <ShieldCheck :size="13" style="flex:0 0 13px;margin-top:2px" />
            <span>本页面仅管理员可进；开启后模拟客户检索：audience='内部' 的资料不可见，本轮已隔离 {{ hiddenInternal }} 条。检索只召回已发布且版本仍有效的切片，旧版不再被召回。</span>
          </div>
          <div v-if="searched" class="mt-16">
            <div v-for="(r, i) in visibleResults" :key="i" class="search-result">
              <div class="row between"><b class="small">{{ r.name }}</b><span class="tag tag-gold">{{ r.score.toFixed(2) }}</span></div>
              <div class="tiny muted mt-8">{{ r.snippet }}</div>
              <div class="tiny muted mt-8">来源 {{ r.source }} · {{ r.version }} · {{ r.audience }} · 已发布</div>
            </div>
            <div v-if="!visibleResults.length" class="empty" style="padding:20px 12px">当前身份/版本下没有符合条件的切片</div>
          </div>
          <div v-else class="empty" style="padding:24px 12px">输入问题验证知识召回效果与引用来源</div>
        </div>
      </section>
    </div>

    <section class="card mb-16">
      <div class="card-head">
        <h3 class="card-title"><BookOpen :size="15" /> 文档列表</h3>
        <div class="row" style="gap:8px">
          <select v-model="collectionFilter">
            <option>全部</option><option v-for="c in collections" :key="c.code">{{ c.name }}</option>
          </select>
          <select v-model="statusFilter"><option>全部</option><option>已发布</option><option>待发布</option><option>已下线</option><option>过期</option></select>
        </div>
      </div>
      <table class="table">
        <thead><tr><th>文档</th><th>集合</th><th>版本</th><th>切片</th><th>受众</th><th>状态</th><th>向量</th><th>更新时间</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="d in filteredDocs" :key="d.id">
            <td>
              <div class="row"><FileText :size="14" color="#64748b" /><div>
                <div class="strong">{{ d.name }} <span v-if="d.demoAdded" class="tag tag-amber" style="font-size:9px">演示新增</span></div>
                <div class="tiny muted">{{ d.owner }} · {{ d.size }} · {{ d.id }}</div>
              </div></div>
            </td>
            <td class="small">{{ d.collection }}</td>
            <td><span class="tag tag-gray">{{ d.version }}</span></td>
            <td class="num">{{ d.chunks }}</td>
            <td>
              <span class="tag" :class="d.audience === '内部' ? 'tag-amber' : 'tag-green'">{{ d.audience }}</span>
              <span v-if="customerIdentity && d.audience === '内部'" class="tiny muted"> · 客户不可见</span>
            </td>
            <td><span class="tag" :class="d.status === '已发布' ? 'tag-green' : d.status === '待发布' ? 'tag-blue' : d.status === '过期' ? 'tag-red' : 'tag-gray'">{{ d.status }}</span></td>
            <td class="num">{{ d.status === '过期' ? 0 : (d.vectors ?? d.chunks) }}</td>
            <td class="small">{{ d.updated }}</td>
            <td>
              <div class="row" style="gap:6px">
                <button class="btn btn-sm" :title="d.status === '已发布' ? '下线' : '发布'" @click="toggleStatus(d)"><Eye :size="12" /></button>
                <button class="btn btn-sm" title="切换版本（旧版切片不再召回）" @click="switchVersion(d)"><ArrowRightLeft :size="12" /></button>
                <button class="btn btn-sm btn-danger" title="删除" @click="pendingDelete = d"><Trash2 :size="12" /></button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <div class="tiny muted" style="padding:12px 20px">公开资料与内部资料按访问范围隔离；上传新版或切换版本后，同一问题只引用新版，旧版切片不再被召回。</div>
    </section>

    <div class="grid mb-16" style="grid-template-columns: minmax(0,1fr) minmax(0,1fr);gap:16px">
      <section class="card">
        <div class="card-head"><h3 class="card-title"><Archive :size="15" /> 删除与归档</h3><span class="tag tag-gray">不物理移除</span></div>
        <div style="padding:12px 20px 18px">
          <template v-if="archivedDocs.length">
            <div v-for="d in archivedDocs" :key="d.id" class="search-result" style="border-left-color:#dc2626">
              <div class="row between"><b class="small">{{ d.name }}</b><span class="tag tag-red">{{ d.status }}</span></div>
              <div class="tiny muted mt-8">1. 状态：{{ d.status }} · 2. source_id {{ d.id }} 向量数：{{ d.vectors }} · 3. 原文件归档：{{ d.archivedPath }}</div>
              <div class="tiny muted mt-8">归档日期 {{ d.deletedAt }} · 检索结果不再召回该切片</div>
            </div>
          </template>
          <div v-else class="empty" style="padding:20px 12px">暂无已删除文档；删除后此处展示「状态过期 / 向量数 0 / 归档路径」三点</div>
        </div>
      </section>

      <section class="card">
        <div class="card-head"><h3 class="card-title"><Clock3 :size="15" /> 置信度重算</h3><span class="tag tag-gray">仅管理员</span></div>
        <div style="padding:12px 20px 18px">
          <template v-if="recalcResult">
            <div class="notice" style="font-size:12px;padding:9px 11px">重算 {{ recalcResult.n }} 条、标记过期 {{ recalcResult.m }} 条 · 基准日 {{ recalcResult.at }}</div>
            <div v-for="(t, i) in recalcResult.expiredTags" :key="i" class="row between" style="padding:7px 0;border-bottom:1px dashed var(--border)">
              <span class="small">{{ t.customer }} · {{ t.label }} <span class="tiny muted">（{{ t.source }} · {{ t.confidence }}）</span></span>
              <span class="tag tag-red">已过期 · {{ t.validUntil }}</span>
            </div>
            <div v-if="!recalcResult.expiredTags.length" class="tiny muted mt-8">没有 valid_until 早于 {{ recalcResult.at }} 的客户标签</div>
            <div class="tiny muted mt-8">来源档位按 OQ-12：风评问卷 0.9 / AI对话提取 0.6 / 用户自述 0.4 / 默认 0.2；不做「行为推断」。</div>
          </template>
          <div v-else class="empty" style="padding:20px 12px">点击右上角「触发置信度重算」查看结果与过期标签</div>
        </div>
      </section>
    </div>

    <div v-if="showUpload" class="overlay" @click.self="showUpload = false">
      <div class="modal">
        <div class="modal-head"><div class="modal-icon"><Upload :size="19" /></div><div><b>上传知识文档</b><div class="tiny muted mt-8">入库后自动按 512 token 分块、重叠 64，保留标题层级</div></div><button class="btn btn-sm btn-ghost" @click="showUpload = false"><X :size="14" /></button></div>
        <div class="modal-body">
          <label class="field"><span>文档名称</span><input v-model="uploadForm.name" class="text-input" placeholder="例如：产品说明书 2026版.md" /></label>
          <label class="field mt-16"><span>目标集合</span><select v-model="uploadForm.collection" class="text-input"><option v-for="c in collections" :key="c.code">{{ c.name }}</option></select></label>
          <label class="field mt-16"><span>访问范围</span><select v-model="uploadForm.audience" class="text-input"><option>公开</option><option>内部</option></select></label>
          <div class="notice gold mt-16" style="font-size:11px"><ShieldCheck :size="14" style="flex:0 0 14px;margin-top:2px" /> 内容受众与访问范围需核验，受限资料不流入公共检索；上传条目标记为「演示新增」。</div>
        </div>
        <div class="modal-foot"><button class="btn" @click="showUpload = false">取消</button><button class="btn btn-primary" @click="submitUpload">确认入库</button></div>
      </div>
    </div>

    <div v-if="pendingDelete" class="overlay" @click.self="pendingDelete = null">
      <div class="modal">
        <div class="modal-head"><div class="modal-icon" style="background:var(--red-soft);color:var(--red)"><Trash2 :size="19" /></div><div><b>确认删除文档</b><div class="tiny muted mt-8">删除后状态变为「过期」、向量数归零、原文件移至归档路径，不从列表物理移除</div></div></div>
        <div class="modal-body">{{ pendingDelete.name }} · {{ pendingDelete.collection }} · {{ pendingDelete.version }} · source_id {{ pendingDelete.id }}</div>
        <div class="modal-foot"><button class="btn" @click="pendingDelete = null">取消</button><button class="btn btn-danger" @click="confirmDelete">确认删除</button></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.stat { display: flex; align-items: center; gap: 14px; padding: 18px 20px; }
.stat-icon { width: 40px; height: 40px; border-radius: 11px; display: grid; place-items: center; }
.stat-label { font-size: 11.5px; color: var(--muted); }
.stat-value { font-size: 22px; font-weight: 700; color: var(--navy-900); margin-top: 3px; }
.collection { padding: 11px 0; border-bottom: 1px dashed var(--border); }
.collection:last-child { border-bottom: none; }
.search-row { display: flex; gap: 8px; }
.search-row input { flex: 1; min-width: 0; border: 1px solid var(--border); border-radius: 9px; padding: 9px 12px; font-size: 12px; outline: none; }
.search-row input:focus { border-color: var(--blue); }
.search-result { padding: 10px 12px; border: 1px solid var(--border); border-left: 3px solid var(--gold-500); border-radius: 8px; margin-bottom: 8px; background: #fffdf7; }
.field { display: grid; gap: 7px; }
.field > span { font-size: 12px; font-weight: 600; color: var(--text-secondary); }
.text-input { width: 100%; border: 1px solid var(--border); border-radius: 9px; padding: 10px 12px; font-size: 12.5px; outline: none; }
</style>
