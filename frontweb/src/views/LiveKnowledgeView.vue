<script setup>
import { ref, onMounted } from 'vue'
import { Search, Upload, Trash2, X } from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store.js'

const docs = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const error = ref('')
const filters = ref({ status: '', knowledge_type: '' })
const keyword = ref('')
const collection = ref('')
const results = ref([])
const searchMessage = ref('')
const searching = ref(false)
const showUpload = ref(false)
const uploading = ref(false)
const deleting = ref(false)
const pendingDelete = ref(null)
const file = ref(null)
const form = ref({ title: '', knowledge_type: 'FAQ', access_scope: '公开', doc_key: '' })
const types = ['产品说明', '政策法规', 'FAQ', '操作指南', '市场研报']
function fail(res) {
  error.value = `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`
}
let listRequest = 0
async function load() {
  const current = ++listRequest
  loading.value = true
  error.value = ''
  const res = await api.knowledgeList({ ...filters.value, page: page.value, page_size: pageSize })
  if (current !== listRequest) return
  loading.value = false
  if (res.code !== 200) { docs.value = []; total.value = 0; fail(res); return }
  docs.value = res.data?.items || []
  total.value = res.data?.total || 0
}
function filter() { page.value = 1; load() }
let searchRequest = 0
function invalidateSearch() {
  ++searchRequest
  searching.value = false
  results.value = []
  searchMessage.value = ''
}
async function search() {
  if (!keyword.value.trim() || searching.value) return
  const current = ++searchRequest
  searching.value = true
  error.value = ''
  results.value = []
  searchMessage.value = ''
  const res = await api.knowledgeSearch({ query: keyword.value.trim(), collection: collection.value || undefined, top_k: 5 })
  if (current !== searchRequest) return
  searching.value = false
  if (res.code !== 200 && res.code !== 1002) { fail(res); return }
  results.value = res.data?.results || []
  searchMessage.value = res.code === 1002 ? (res.message || '没有检索到相关资料') : `召回 ${results.value.length} 条知识片段`
}
function chooseFile(event) { file.value = event.target.files?.[0] || null }
async function upload() {
  if (uploading.value) return
  if (!file.value) { error.value = '请选择 txt、md 或 docx 文件'; return }
  if (file.value.size > 10 * 1024 * 1024) { error.value = '文件不能超过 10 MB'; return }
  const body = new FormData()
  body.append('file', file.value)
  body.append('knowledge_type', form.value.knowledge_type)
  body.append('access_scope', form.value.access_scope)
  if (form.value.title.trim()) body.append('title', form.value.title.trim())
  if (form.value.doc_key.trim()) body.append('doc_key', form.value.doc_key.trim())
  uploading.value = true
  error.value = ''
  const res = await api.knowledgeUpload(body)
  uploading.value = false
  if (res.code !== 200) { fail(res); return }
  showUpload.value = false
  file.value = null
  form.value = { title: '', knowledge_type: 'FAQ', access_scope: '公开', doc_key: '' }
  invalidateSearch()
  store.notify(`文档已入库：${res.data.version} · ${res.data.chunk_count} 条切片`)
  await load()
}
async function remove() {
  if (!pendingDelete.value || deleting.value) return
  deleting.value = true
  error.value = ''
  const res = await api.knowledgeDelete(pendingDelete.value.id)
  deleting.value = false
  if (res.code !== 200) { fail(res); return }
  pendingDelete.value = null
  invalidateSearch()
  store.notify(`文档已${res.data.status}，移除 ${res.data.deleted_vectors} 条向量`)
  await load()
}
onMounted(load)
</script>

<template>
  <div>
    <div class="page-heading"><div><h1 class="page-title">知识库管理</h1><p class="page-desc">文档、版本和检索范围由服务端管理。</p></div><button class="btn btn-primary" @click="showUpload = true"><Upload :size="14" /> 上传文档</button></div>
    <div v-if="error" class="notice red mb-16" role="alert">{{ error }}</div>
    <section class="card card-pad mb-16">
      <h2 class="card-title">知识检索</h2>
      <form class="row mt-12" @submit.prevent="search">
        <input v-model="keyword" maxlength="2000" placeholder="例如：基金申购后多久确认" aria-label="知识检索问题" style="flex:1" />
        <select v-model="collection" aria-label="检索集合"><option value="">全部集合</option><option value="faq">FAQ</option><option value="product">产品</option><option value="policy">政策</option></select>
        <button class="btn" :disabled="searching"><Search :size="14" /> {{ searching ? '检索中…' : '检索' }}</button>
      </form>
      <p role="status" class="small muted">{{ searchMessage }}</p>
      <div v-for="(r, i) in results" :key="i" class="card card-pad mt-12">
        <b>{{ r.title || r.source }}</b><p style="white-space:pre-wrap">{{ r.content }}</p>
        <span class="small muted">来源：{{ r.source }} · {{ r.collection }} · 相关度 {{ r.score ?? '—' }}</span>
      </div>
    </section>
    <section class="card" style="overflow:auto">
      <div class="card-head"><h2 class="card-title">文档列表 · 共 {{ total }} 份</h2><div class="row">
        <select v-model="filters.knowledge_type" aria-label="知识类型" @change="filter"><option value="">全部类型</option><option v-for="t in types" :key="t">{{ t }}</option></select>
        <select v-model="filters.status" aria-label="文档状态" @change="filter"><option value="">全部状态</option><option>有效</option><option>过期</option><option>草稿</option></select>
      </div></div>
      <table class="table"><thead><tr><th>文档</th><th>知识类型</th><th>版本</th><th>切片</th><th>访问范围</th><th>状态</th><th>更新时间</th><th>操作</th></tr></thead>
        <tbody><tr v-for="d in docs" :key="d.id"><td>{{ d.title }}<div class="tiny muted">{{ d.doc_key }}</div></td><td>{{ d.knowledge_type }}</td><td>{{ d.version }}</td><td>{{ d.chunk_count }}</td><td>{{ d.access_scope }}</td><td>{{ d.status }}</td><td>{{ d.update_time }}</td><td><button class="btn btn-sm btn-danger" :disabled="d.status === '过期'" @click="pendingDelete = d"><Trash2 :size="12" /> 删除</button></td></tr></tbody>
      </table>
      <div v-if="!docs.length" class="empty">{{ loading ? '正在加载…' : '暂无文档' }}</div>
      <div class="row between card-pad"><span>第 {{ page }} 页</span><div class="row"><button class="btn btn-sm" :disabled="page <= 1 || loading" @click="page--; load()">上一页</button><button class="btn btn-sm" :disabled="page * pageSize >= total || loading" @click="page++; load()">下一页</button></div></div>
    </section>
    <div v-if="showUpload" class="overlay" @click.self="!uploading && (showUpload = false)">
      <form class="modal" role="dialog" aria-modal="true" aria-labelledby="upload-title" @submit.prevent="upload">
        <div class="modal-head"><b id="upload-title">上传知识文档</b><button type="button" class="btn btn-sm" :disabled="uploading" aria-label="关闭上传" @click="showUpload = false"><X :size="14" /></button></div>
        <div class="modal-body grid">
          <label>文档文件（txt / md / docx，最大 10 MB）<input type="file" accept=".txt,.md,.docx" required @change="chooseFile" /></label>
          <label>标题（可选）<input v-model="form.title" /></label>
          <label>知识类型 <select v-model="form.knowledge_type"><option v-for="t in types" :key="t">{{ t }}</option></select></label>
          <label>访问范围 <select v-model="form.access_scope"><option>公开</option><option>内部</option></select></label>
          <label>已有文档 doc_key（上传新版本时填写）<input v-model="form.doc_key" /></label>
          <div v-if="error" class="notice red" role="alert">{{ error }}</div>
        </div>
        <div class="modal-foot"><button type="button" class="btn" :disabled="uploading" @click="showUpload = false">取消</button><button class="btn btn-primary" :disabled="uploading">{{ uploading ? '入库中…' : '确认入库' }}</button></div>
      </form>
    </div>
    <div v-if="pendingDelete" class="overlay">
      <section class="modal" role="dialog" aria-modal="true" aria-labelledby="delete-title"><div class="modal-head"><b id="delete-title">确认删除文档</b></div><div class="modal-body">{{ pendingDelete.title }}：删除后标记过期并移除向量。</div><div v-if="error" class="notice red" role="alert">{{ error }}</div><div class="modal-foot"><button class="btn" :disabled="deleting" @click="pendingDelete = null">取消</button><button class="btn btn-danger" :disabled="deleting" @click="remove">{{ deleting ? '删除中…' : '确认删除' }}</button></div></section>
    </div>
  </div>
</template>
