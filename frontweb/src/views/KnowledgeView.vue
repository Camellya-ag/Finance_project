<script setup>
import { computed, onMounted, ref } from 'vue'
import {
  BookOpen, Search, Upload, Trash2, FileText, Database, Layers3,
  CircleCheck, CircleAlert, ShieldCheck, RefreshCw, Eye, ArrowRightLeft,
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
        <el-tag size="small" type="success"><ShieldCheck :size="12" style="margin-right:3px" /> 管理员</el-tag>
        <el-button @click="recalculate"><RefreshCw :size="14" style="margin-right:3px" /> 触发置信度重算</el-button>
        <el-button type="primary" @click="showUpload = true"><Upload :size="14" style="margin-right:3px" /> 上传文档</el-button>
      </div>
    </div>

    <el-alert v-if="apiError" type="error" :closable="false" show-icon class="mb-16" style="font-size:11.5px" :title="apiError" />

    <el-row class="mb-16" :gutter="16" style="row-gap:16px">
      <el-col v-for="s in stats" :key="s.label" :xs="24" :md="6">
        <el-card><div class="row" style="gap:14px">
            <div class="stat-icon" :style="{ background: s.color + '18', color: s.color }"><component :is="s.icon" :size="18" /></div>
            <div><div class="stat-label">{{ s.label }}</div><div class="stat-value">{{ s.value }}</div></div>
          </div></el-card>
      </el-col>
    </el-row>

    <el-row class="mb-16" :gutter="16" style="row-gap:16px">
      <el-col :xs="24" :md="12">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between"><h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><Database :size="15" /> 向量集合</h3><el-tag size="small" type="info" effect="plain">由当前文档列表计算</el-tag></div>
          </template>
          <div style="padding:14px 20px 20px">
            <div v-for="c in collections" :key="c.code" class="collection">
              <div class="row between"><b class="small">{{ c.name }}</b><el-tag size="small" type="success"><CircleCheck :size="11" style="margin-right:3px" /> {{ c.status }}</el-tag></div>
              <div class="tiny muted mt-8">{{ c.code }} · {{ c.index }} · TopK {{ c.name.includes('FAQ') ? 3 : 5 }} · 阈值 {{ c.threshold }}（OQ-10）</div>
              <el-progress class="mt-8" :percentage="Math.min(c.count / 130 * 100, 100)" color="var(--blue)" :show-text="false" :stroke-width="5" />
              <div class="tiny muted mt-8">{{ c.count }} 条切片</div>
            </div>
            <div class="tiny muted mt-12">计数口径：DR-05 7 份主资料（FAQ 39 / 产品 101 / 政策 123）；KD008 内部新人指南与 KD009 演示新增单独展示，不计入块数。删除后过期文档的块数从集合中移除。</div>
          </div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="12">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between"><h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><Search :size="15" /> 检索验证</h3><el-tag size="small" type="primary">RAG 召回测试</el-tag></div>
          </template>
          <div style="padding:16px 20px 20px">
            <div class="search-row">
              <el-input v-model="keyword" placeholder="输入问题，例如：基金申购后多久确认" clearable style="flex:1" @keyup.enter="doSearch" />
              <el-button type="primary" @click="doSearch"><Search :size="14" style="margin-right:3px" /> 检索</el-button>
            </div>
            <div class="row mt-12" style="gap:6px">
              <el-checkbox v-model="customerIdentity">以客户身份检索（演示）</el-checkbox>
              <el-tag size="small" type="warning">内部资料隔离</el-tag>
            </div>
            <el-alert type="warning" :closable="false" show-icon class="mt-12" style="font-size:11px;padding:9px 11px">
              <span>本页面仅管理员可进；开启后模拟客户检索：audience='内部' 的资料不可见，本轮已隔离 {{ hiddenInternal }} 条。检索只召回已发布且版本仍有效的切片，旧版不再被召回。</span>
            </el-alert>
            <div v-if="searched" class="mt-16">
              <el-card v-for="(r, i) in visibleResults" :key="i" class="mb-12" :body-style="{ padding: '10px 12px' }">
                <template #header><div class="row between"><b class="small">{{ r.name }}</b><el-tag size="small" type="warning" effect="plain">{{ r.score.toFixed(2) }}</el-tag></div></template>
                <div class="tiny muted mt-8">{{ r.snippet }}</div>
                <div class="tiny muted mt-8">来源 {{ r.source }} · {{ r.version }} · {{ r.audience }} · 已发布</div>
              </el-card>
              <el-empty v-if="!visibleResults.length" style="padding:20px 12px" description="当前身份/版本下没有符合条件的切片" :image-size="60" />
            </div>
            <el-empty v-else style="padding:24px 12px" description="输入问题验证知识召回效果与引用来源" :image-size="60" />
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-card class="mb-16" :body-style="{ padding: '0' }">
      <template #header>
        <div class="between">
          <h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><BookOpen :size="15" /> 文档列表</h3>
          <div class="row" style="gap:8px">
            <el-select v-model="collectionFilter" style="width:130px">
              <el-option value="全部" label="全部" /><el-option v-for="c in collections" :key="c.code" :value="c.name" :label="c.name" />
            </el-select>
            <el-select v-model="statusFilter" style="width:110px">
              <el-option value="全部" label="全部" /><el-option value="已发布" label="已发布" /><el-option value="待发布" label="待发布" /><el-option value="已下线" label="已下线" /><el-option value="过期" label="过期" />
            </el-select>
          </div>
        </div>
      </template>
      <el-table :data="filteredDocs" style="width:100%">
        <el-table-column label="文档" min-width="200">
          <template #default="{ row }">
            <div class="row"><FileText :size="14" color="#64748b" /><div>
                <div class="strong">{{ row.name }} <el-tag v-if="row.demoAdded" size="small" type="warning" style="font-size:9px">演示新增</el-tag></div>
                <div class="tiny muted">{{ row.owner }} · {{ row.size }} · {{ row.id }}</div>
              </div></div>
          </template>
        </el-table-column>
        <el-table-column label="集合" width="110">
          <template #default="{ row }"><span class="small">{{ row.collection }}</span></template>
        </el-table-column>
        <el-table-column label="版本" width="80">
          <template #default="{ row }"><el-tag size="small" type="info" effect="plain">{{ row.version }}</el-tag></template>
        </el-table-column>
        <el-table-column label="切片" prop="chunks" width="70" align="right" />
        <el-table-column label="受众" width="110">
          <template #default="{ row }">
            <el-tag size="small" :type="row.audience === '内部' ? 'warning' : 'success'">{{ row.audience }}</el-tag>
            <span v-if="customerIdentity && row.audience === '内部'" class="tiny muted"> · 客户不可见</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }"><el-tag size="small" :type="row.status === '已发布' ? 'success' : row.status === '待发布' ? 'primary' : row.status === '过期' ? 'danger' : 'info'">{{ row.status }}</el-tag></template>
        </el-table-column>
        <el-table-column label="向量" width="70" align="right">
          <template #default="{ row }"><span class="num">{{ row.status === '过期' ? 0 : (row.vectors ?? row.chunks) }}</span></template>
        </el-table-column>
        <el-table-column label="更新时间" width="150">
          <template #default="{ row }"><span class="small">{{ row.updated }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <div class="row" style="gap:6px">
              <el-button size="small" :title="row.status === '已发布' ? '下线' : '发布'" @click="toggleStatus(row)"><Eye :size="12" /></el-button>
              <el-button size="small" title="切换版本（旧版切片不再召回）" @click="switchVersion(row)"><ArrowRightLeft :size="12" /></el-button>
              <el-button size="small" type="danger" plain title="删除" @click="pendingDelete = row"><Trash2 :size="12" /></el-button>
            </div>
          </template>
        </el-table-column>
        <template #empty>暂无数据</template>
      </el-table>
      <div class="tiny muted" style="padding:12px 20px">公开资料与内部资料按访问范围隔离；上传新版或切换版本后，同一问题只引用新版，旧版切片不再被召回。</div>
    </el-card>

    <el-row class="mb-16" :gutter="16" style="row-gap:16px">
      <el-col :xs="24" :md="12">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between"><h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><Archive :size="15" /> 删除与归档</h3><el-tag size="small" type="info" effect="plain">不物理移除</el-tag></div>
          </template>
          <div style="padding:12px 20px 18px">
            <template v-if="archivedDocs.length">
              <el-card v-for="d in archivedDocs" :key="d.id" class="mb-12" :body-style="{ padding: '10px 12px' }">
                <template #header><div class="row between"><b class="small">{{ d.name }}</b><el-tag size="small" type="danger">{{ d.status }}</el-tag></div></template>
                <div class="tiny muted mt-8">1. 状态：{{ d.status }} · 2. source_id {{ d.id }} 向量数：{{ d.vectors }} · 3. 原文件归档：{{ d.archivedPath }}</div>
                <div class="tiny muted mt-8">归档日期 {{ d.deletedAt }} · 检索结果不再召回该切片</div>
              </el-card>
            </template>
            <el-empty v-else style="padding:20px 12px" description="暂无已删除文档；删除后此处展示「状态过期 / 向量数 0 / 归档路径」三点" :image-size="60" />
          </div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="12">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between"><h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><Clock3 :size="15" /> 置信度重算</h3><el-tag size="small" type="info" effect="plain">仅管理员</el-tag></div>
          </template>
          <div style="padding:12px 20px 18px">
            <template v-if="recalcResult">
              <el-alert type="info" :closable="false" show-icon style="font-size:12px;padding:9px 11px" :title="`重算 ${recalcResult.n} 条、标记过期 ${recalcResult.m} 条 · 基准日 ${recalcResult.at}`" />
              <div v-for="(t, i) in recalcResult.expiredTags" :key="i" class="row between" style="padding:7px 0;border-bottom:1px dashed var(--border)">
                <span class="small">{{ t.customer }} · {{ t.label }} <span class="tiny muted">（{{ t.source }} · {{ t.confidence }}）</span></span>
                <el-tag size="small" type="danger">已过期 · {{ t.validUntil }}</el-tag>
              </div>
              <div v-if="!recalcResult.expiredTags.length" class="tiny muted mt-8">没有 valid_until 早于 {{ recalcResult.at }} 的客户标签</div>
              <div class="tiny muted mt-8">来源档位按 OQ-12：风评问卷 0.9 / AI对话提取 0.6 / 用户自述 0.4 / 默认 0.2；不做「行为推断」。</div>
            </template>
            <el-empty v-else style="padding:20px 12px" description="点击右上角「触发置信度重算」查看结果与过期标签" :image-size="60" />
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-dialog v-model="showUpload" title="上传知识文档" width="min(520px, 94vw)">
      <div class="tiny muted" style="margin-bottom:14px">入库后自动按 512 token 分块、重叠 64，保留标题层级</div>
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="文档名称"><el-input v-model="uploadForm.name" placeholder="例如：产品说明书 2026版.md" /></el-form-item>
        <el-form-item label="目标集合">
          <el-select v-model="uploadForm.collection" style="width:100%">
            <el-option v-for="c in collections" :key="c.code" :value="c.name" :label="c.name" />
          </el-select>
        </el-form-item>
        <el-form-item label="访问范围">
          <el-select v-model="uploadForm.audience" style="width:100%">
            <el-option value="公开" label="公开" /><el-option value="内部" label="内部" />
          </el-select>
        </el-form-item>
      </el-form>
      <el-alert type="warning" :closable="false" show-icon class="mt-16" style="font-size:11px" title="内容受众与访问范围需核验，受限资料不流入公共检索；上传条目标记为「演示新增」。" />
      <template #footer>
        <el-button @click="showUpload = false">取消</el-button>
        <el-button type="primary" @click="submitUpload">确认入库</el-button>
      </template>
    </el-dialog>

    <el-dialog :model-value="Boolean(pendingDelete)" title="确认删除文档" width="min(520px, 94vw)" @close="pendingDelete = null">
      <div class="tiny muted" style="margin-bottom:14px">删除后状态变为「过期」、向量数归零、原文件移至归档路径，不从列表物理移除</div>
      <template v-if="pendingDelete">{{ pendingDelete.name }} · {{ pendingDelete.collection }} · {{ pendingDelete.version }} · source_id {{ pendingDelete.id }}</template>
      <template #footer>
        <el-button @click="pendingDelete = null">取消</el-button>
        <el-button type="danger" plain @click="confirmDelete">确认删除</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<style scoped>
.stat-icon { width: 40px; height: 40px; border-radius: 11px; display: grid; place-items: center; }
.stat-label { font-size: 11.5px; color: var(--muted); }
.stat-value { font-size: 22px; font-weight: 700; color: var(--navy-900); margin-top: 3px; }
.collection { padding: 11px 0; border-bottom: 1px dashed var(--border); }
.collection:last-child { border-bottom: none; }
.search-row { display: flex; gap: 8px; }
/* Element Plus 微调：表格操作列小图标按钮去掉默认间距（间距由 .row gap 控制） */
:deep(.el-table .el-button + .el-button) { margin-left: 0; }
</style>
