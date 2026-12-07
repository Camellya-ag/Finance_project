<script setup>
import { ref, computed, onMounted } from 'vue'
import { Search } from 'lucide-vue-next'
import api from '../api/index.js'
import CustomerSelect from '../components/CustomerSelect.vue'
import { store } from '../store.js'

const isCustomer = computed(() => store.role === 'customer')
// 客户本人固定为登录 ID；理财顾问手工输入客户 ID，归属由服务端授权
const inputId = ref(isCustomer.value ? String(store.customerId || '') : '')
const customerId = ref('')

const questions = ref([])
const version = ref('')
const qLoading = ref(false)
const qError = ref('')
const answers = ref({}) // q -> 'A'..'D'

const history = ref([])
const hLoading = ref(false)
const hError = ref('')

const submitting = ref(false)
const submitError = ref('')
const result = ref(null)

const answeredCount = computed(() => Object.keys(answers.value).length)
const totalCount = computed(() => questions.value.length)
const allAnswered = computed(() => totalCount.value > 0 && answeredCount.value === totalCount.value)

function failText(res) {
  return `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`
}

async function loadQuestionnaire() {
  if (qLoading.value) return
  qLoading.value = true
  qError.value = ''
  const res = await api.questionnaire()
  qLoading.value = false
  if (res.code !== 200) { qError.value = failText(res); return }
  version.value = res.data?.questionnaire_version || ''
  questions.value = res.data?.questions || []
}

let histRequest = 0
async function loadHistory() {
  if (!customerId.value) return
  const current = ++histRequest
  hLoading.value = true
  hError.value = ''
  const res = await api.assessmentHistory(customerId.value)
  if (current !== histRequest) return
  hLoading.value = false
  if (res.code !== 200) { history.value = []; hError.value = failText(res); return }
  history.value = Array.isArray(res.data) ? res.data : []
}

async function applyCustomer() {
  const id = isCustomer.value ? store.customerId : String(inputId.value ?? '').trim()
  if (!id || !/^\d+$/.test(String(id))) {
    hError.value = '请输入有效的客户 ID（数字）；服务端将检查客户归属。'
    return
  }
  customerId.value = String(id)
  answers.value = {}
  result.value = null
  submitError.value = ''
  await loadHistory()
}

async function submit() {
  if (submitting.value) return
  submitError.value = ''
  if (!allAnswered.value) {
    // 前端先提示；服务端 400 同样会在下方正确显示
    submitError.value = `还有 ${totalCount.value - answeredCount.value} 题未作答，请答满 ${totalCount.value} 题后再提交。`
    return
  }
  if (!customerId.value) {
    submitError.value = '请先确定测评对象（客户 ID）。'
    return
  }
  // 每次点击生成新的 request_id；服务端按它幂等，重复提交返回第一次的结果
  const requestId = crypto.randomUUID()
  submitting.value = true
  const res = await api.assessment(customerId.value, {
    request_id: requestId,
    questionnaire_version: version.value,
    answers: questions.value.map((q) => ({ q: q.q, a: answers.value[q.q] })),
  })
  submitting.value = false
  if (res.code !== 200) { submitError.value = failText(res); return }
  result.value = res.data
  store.notify(`风评提交成功：${res.data?.formal_risk_level_code || res.data?.risk_level_code} · 有效期至 ${res.data?.valid_until}`)
  await loadHistory()
}

onMounted(async () => {
  await loadQuestionnaire()
  if (isCustomer.value && store.customerId) await applyCustomer()
})
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">风险测评问卷</span></template>
      <template #extra><el-text type="info" size="small">分数与等级由服务端评定，本页只展示服务端结果。</el-text></template>
    </el-page-header>

    <el-card shadow="never" class="mb-16" v-if="!isCustomer">
      <el-form class="row" inline style="align-items:flex-start" @submit.prevent="applyCustomer">
        <CustomerSelect v-model="inputId" width="260px" placeholder="输入客户 ID（数字）" @keyup.enter="applyCustomer" />
        <el-button type="primary" native-type="submit">
          <Search :size="14" style="margin-right:4px" />确定测评对象
        </el-button>
      </el-form>
    </el-card>

    <el-alert v-if="qError" class="mb-16" type="error" :title="qError" :closable="false" show-icon />

    <el-card class="mb-16" v-loading="qLoading">
      <template #header><div class="between wrap">
        <h2 class="row small strong">问卷 · {{ totalCount }} 题 · 版本 {{ version || '—' }}</h2>
        <el-tag size="small" :type="allAnswered ? 'success' : 'info'" effect="plain">已答 {{ answeredCount }} / {{ totalCount }}</el-tag>
      </div></template>
      <el-empty v-if="!qLoading && !questions.length && !qError" description="问卷加载失败" :image-size="56" />
      <div v-for="q in questions" :key="q.q" class="q-item">
        <div class="small strong mb-12">第 {{ q.q }} 题 · {{ q.title }}<span class="tiny muted" style="margin-left:8px">{{ q.dimension }}</span></div>
        <el-radio-group v-model="answers[q.q]">
          <el-radio v-for="o in q.options" :key="o.key" :value="o.key" style="display:flex;margin:6px 0;height:auto;white-space:normal">
            <span class="small">{{ o.key }}. {{ o.text }}</span>
          </el-radio>
        </el-radio-group>
      </div>
      <div class="row mt-16" style="gap:12px;align-items:center;flex-wrap:wrap">
        <el-button type="primary" size="large" :loading="submitting" :disabled="!customerId" @click="submit">
          {{ submitting ? '提交中…' : (customerId ? '提交测评' : '请先确定测评对象') }}
        </el-button>
        <span class="tiny muted">提交后由服务端评定分数与等级；重复提交按 request_id 幂等，不会新增记录。</span>
      </div>
      <el-alert v-if="submitError" class="mt-12" type="error" :title="submitError" :closable="false" show-icon />
      <el-alert v-if="result" class="mt-12" type="success" :closable="false" show-icon>
        <template #title>测评完成：问卷 {{ result.total_score }} 分 · {{ result.risk_level_code }}（{{ result.risk_level }}）</template>
        <template #default>
          <div>正式风险等级：{{ result.formal_risk_level_code || '—' }} · 有效期至 {{ result.valid_until }} · 需人工复核：{{ result.need_manual_review ? '是' : '否' }}</div>
        </template>
      </el-alert>
    </el-card>

    <el-card>
      <template #header><div class="between wrap">
        <h2 class="row small strong">风评历史 · 共 {{ history.length }} 次</h2>
        <el-button size="small" :loading="hLoading" :disabled="!customerId" @click="loadHistory">刷新</el-button>
      </div></template>
      <el-alert v-if="hError" class="mb-16" type="error" :title="hError" :closable="false" show-icon />
      <el-table v-loading="hLoading" :data="history" size="small" style="width:100%">
        <el-table-column prop="assessment_date" label="评估日期" width="110" />
        <el-table-column prop="total_score" label="总分" width="80" align="right" />
        <el-table-column label="等级" width="110">
          <template #default="{ row }"><el-tag size="small" effect="plain">{{ row.risk_level_code }} · {{ row.risk_level }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="valid_until" label="有效期至" width="110" />
        <el-table-column prop="assessor_type" label="评估方式" width="100" />
        <el-table-column prop="questionnaire_version" label="问卷版本" width="90" />
        <el-table-column prop="request_id" label="request_id" min-width="180" show-overflow-tooltip />
        <template #empty><el-empty :description="customerId ? '暂无风评记录' : '确定测评对象后显示历史'" :image-size="56" /></template>
      </el-table>
    </el-card>
  </div>
</template>

<style scoped>
.q-item { padding: 14px 0; border-bottom: 1px dashed var(--border); }
.q-item:last-of-type { border-bottom: none; }
</style>
