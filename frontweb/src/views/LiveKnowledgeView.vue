<script setup>
import { ref, onMounted } from 'vue'
import { Search, Upload, Trash2 } from 'lucide-vue-next'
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
const uploadRef = ref(null)
const form = ref({ title: '', knowledge_type: 'FAQ', access_scope: '公开', doc_key: '' })
const types = ['产品说明', '政策法规', 'FAQ', '操作指南', '市场研报']
const statusTagType = { 有效: 'success', 过期: 'info', 草稿: 'warning' }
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
function chooseFile(uploadFile) { file.value = uploadFile.raw || null }
function removeFile() { file.value = null }
function replaceFile(files) {
  uploadRef.value?.clearFiles()
  uploadRef.value?.handleStart(files[0])
}
function openUpload() {
  showUpload.value = true
  error.value = ''
}
function resetUpload() {
  file.value = null
  uploadRef.value?.clearFiles()
  form.value = { title: '', knowledge_type: 'FAQ', access_scope: '公开', doc_key: '' }
}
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
  resetUpload()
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
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">知识库管理</span></template>
      <template #extra>
        <el-text type="info" size="small" style="margin-right:12px">文档、版本和检索范围由服务端管理。</el-text>
        <el-button type="primary" size="small" @click="openUpload"><Upload :size="14" style="margin-right:4px" />上传文档</el-button>
      </template>
    </el-page-header>
    <el-alert v-if="error" class="mb-16" type="error" :title="error" :closable="false" show-icon />

    <el-card class="mb-16">
      <template #header><h2 class="row small strong">知识检索</h2></template>
      <el-form class="row mt-12" inline @submit.prevent="search">
        <el-input
          v-model="keyword"
          maxlength="2000"
          placeholder="例如：基金申购后多久确认"
          aria-label="知识检索问题"
          clearable
          style="width: min(420px, 50vw)"
          @keyup.enter="search"
        />
        <el-select v-model="collection" placeholder="全部集合" aria-label="检索集合" clearable style="width: 120px">
          <el-option value="faq" label="FAQ" />
          <el-option value="product" label="产品" />
          <el-option value="policy" label="政策" />
        </el-select>
        <el-button native-type="submit" :loading="searching"><Search v-if="!searching" :size="14" style="margin-right:4px" />{{ searching ? '检索中…' : '检索' }}</el-button>
      </el-form>
      <p role="status" class="small muted">{{ searchMessage }}</p>
      <el-card v-for="(r, i) in results" :key="i" class="mt-12">
        <template #header><b>{{ r.title || r.source }}</b></template><p style="white-space:pre-wrap">{{ r.content }}</p>
        <span class="small muted">来源：{{ r.source }} · {{ r.collection }} · 相关度 {{ r.score ?? '—' }}</span>
      </el-card>
    </el-card>

    <el-card>
      <template #header><div class="between wrap">
        <h2 class="row small strong">文档列表 · 共 {{ total }} 份</h2>
        <div class="row">
          <el-select v-model="filters.knowledge_type" placeholder="全部类型" aria-label="知识类型" clearable style="width: 130px" @change="filter">
            <el-option v-for="t in types" :key="t" :value="t" :label="t" />
          </el-select>
          <el-select v-model="filters.status" placeholder="全部状态" aria-label="文档状态" clearable style="width: 110px" @change="filter">
            <el-option value="有效" label="有效" />
            <el-option value="过期" label="过期" />
            <el-option value="草稿" label="草稿" />
          </el-select>
        </div>
      </div></template>
      <el-table v-loading="loading" :data="docs" style="width: 100%">
        <el-table-column label="文档" min-width="200">
          <template #default="{ row }">
            {{ row.title }}
            <div class="tiny muted mono">{{ row.doc_key }}</div>
          </template>
        </el-table-column>
        <el-table-column prop="knowledge_type" label="知识类型" width="100" />
        <el-table-column prop="version" label="版本" width="90" />
        <el-table-column prop="chunk_count" label="切片" width="70" align="right" />
        <el-table-column prop="access_scope" label="访问范围" width="90" />
        <el-table-column label="状态" width="80">
          <template #default="{ row }">
            <el-tag :type="statusTagType[row.status] || 'info'" size="small">{{ row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="update_time" label="更新时间" width="170" />
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button type="danger" size="small" plain :disabled="row.status === '过期'" @click="pendingDelete = row">
              <Trash2 :size="12" style="margin-right:3px" />删除
            </el-button>
          </template>
        </el-table-column>
        <template #empty><el-empty :description="loading ? '正在加载…' : '暂无文档'" :image-size="64" /></template>
      </el-table>
      <div class="row between mt-16">
        <span class="small muted">共 {{ total }} 份</span>
        <el-pagination
          v-model:current-page="page"
          :page-size="pageSize"
          :total="total"
          layout="prev, pager, next"
          background
          :disabled="loading"
          @current-change="load"
        />
      </div>
    </el-card>

    <el-dialog v-model="showUpload" title="上传知识文档" width="min(480px, 94vw)">
      <el-form label-position="top" @submit.prevent="upload">
        <el-form-item label="文档文件（txt / md / docx，最大 10 MB）" required>
          <el-upload ref="uploadRef" :auto-upload="false" accept=".txt,.md,.docx" :limit="1"
            :on-change="chooseFile" :on-remove="removeFile" :on-exceed="replaceFile" :disabled="uploading">
            <el-button>选择文档</el-button>
          </el-upload>
        </el-form-item>
        <el-form-item label="标题（可选）">
          <el-input v-model="form.title" maxlength="200" />
        </el-form-item>
        <el-form-item label="知识类型">
          <el-select v-model="form.knowledge_type" style="width: 100%">
            <el-option v-for="t in types" :key="t" :value="t" :label="t" />
          </el-select>
        </el-form-item>
        <el-form-item label="访问范围">
          <el-select v-model="form.access_scope" style="width: 100%">
            <el-option value="公开" label="公开" />
            <el-option value="内部" label="内部" />
          </el-select>
        </el-form-item>
        <el-form-item label="已有文档 doc_key（上传新版本时填写）">
          <el-input v-model="form.doc_key" maxlength="64" />
        </el-form-item>
        <el-alert v-if="error" type="error" :title="error" :closable="false" show-icon />
      </el-form>
      <template #footer>
        <el-button :disabled="uploading" @click="showUpload = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="upload">{{ uploading ? '入库中…' : '确认入库' }}</el-button>
      </template>
    </el-dialog>

    <el-dialog :model-value="Boolean(pendingDelete)" title="确认删除文档" width="min(420px, 94vw)" @close="pendingDelete = null">
      <span v-if="pendingDelete">{{ pendingDelete.title }}：删除后标记过期并移除向量。</span>
      <template #footer>
        <el-button :disabled="deleting" @click="pendingDelete = null">取消</el-button>
        <el-button type="danger" :loading="deleting" @click="remove">{{ deleting ? '删除中…' : '确认删除' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>
