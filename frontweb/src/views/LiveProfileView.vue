<script setup>
import { ref, computed, onMounted } from 'vue'
import { Search, Pencil, Plus, ShieldAlert } from 'lucide-vue-next'
import api from '../api/index.js'
import CustomerSelect from '../components/CustomerSelect.vue'
import { store } from '../store.js'

const isCustomer = computed(() => store.role === 'customer')
const isAdvisor = computed(() => store.role === 'advisor')
// 客户本人固定为登录 ID，员工手工输入，归属由服务端授权决定
const inputId = ref(isCustomer.value ? String(store.customerId || '') : '')
const customerId = ref('')
const loading = ref(false)
const error = ref('')
const profile = ref(null)
const emptyProfile = ref(false) // 404「请先完成风险测评」

// 编辑 / 创建弹窗
const dialogVisible = ref(false)
const dialogMode = ref('edit') // edit | create
const saving = ref(false)
const formError = ref('')
const form = ref(emptyForm())
function emptyForm() {
  return {
    customer_id: '',
    investment_experience: '',
    occupation: '',
    annual_income_range: '',
    annual_income: '',
    total_assets: '',
    asset_allocation: '',
    product_preference: '',
  }
}
const experiences = ['0-1年', '1-3年', '3-5年', '5-10年', '10年以上']
const riskTagType = { C1: 'success', C2: 'primary', C3: 'warning', C4: 'danger', C5: 'danger' }
const sourceTagType = { 风评问卷: 'primary', AI对话提取: 'success', 用户自述: 'warning', 默认值: 'info' }

function fail(res) {
  error.value = `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`
}

let loadRequest = 0
async function load() {
  const id = isCustomer.value ? store.customerId : String(inputId.value ?? '').trim()
  if (!id || !/^\d+$/.test(String(id))) {
    error.value = '请输入有效的客户 ID（数字）；服务端将检查客户归属。'
    return
  }
  const current = ++loadRequest
  loading.value = true
  error.value = ''
  profile.value = null
  emptyProfile.value = false
  const res = await api.profile(id)
  if (current !== loadRequest) return
  loading.value = false
  if (res.code === 404) {
    customerId.value = String(id)
    emptyProfile.value = true
    error.value = `【404】${res.message || '请先完成风险测评'}`
    return
  }
  if (res.code !== 200) { customerId.value = ''; fail(res); return }
  customerId.value = String(id)
  profile.value = res.data
}

// 展示行：金额按字符串原样显示，不转浮点
const infoRows = computed(() => {
  if (!profile.value) return []
  const p = profile.value
  return [
    ['客户编号', p.customer_id],
    ['姓名', p.real_name],
    ['客户分层', p.customer_level],
    ['证件号', p.id_card],
    ['手机号', p.phone],
    ['银行卡号', p.bank_card],
    ['职业', p.occupation],
    ['年收入区间', p.annual_income_range],
    ['年收入（元）', p.annual_income],
    ['总资产（元）', p.total_assets],
    ['投资经验', p.investment_experience],
    ['问卷得分', p.risk_score],
    ['画像版本', p.profile_version],
    ['标签置信度均值', p.confidence_score],
  ].filter(([, v]) => v !== undefined)
})
const dictRows = computed(() => {
  if (!profile.value) return []
  const rows = []
  for (const [label, value] of [['资产配置', profile.value.asset_allocation], ['产品偏好', profile.value.product_preference]]) {
    if (value && typeof value === 'object' && Object.keys(value).length) {
      rows.push({ label, items: Object.entries(value).map(([k, v]) => `${k}：${v}`) })
    }
  }
  return rows
})

function openEdit() {
  const p = profile.value
  form.value = {
    customer_id: customerId.value,
    investment_experience: p.investment_experience || '',
    occupation: p.occupation || '',
    annual_income_range: p.annual_income_range || '',
    annual_income: p.annual_income ?? '',
    total_assets: p.total_assets ?? '',
    asset_allocation: p.asset_allocation ? JSON.stringify(p.asset_allocation, null, 2) : '',
    product_preference: p.product_preference ? JSON.stringify(p.product_preference, null, 2) : '',
  }
  dialogMode.value = 'edit'
  formError.value = ''
  dialogVisible.value = true
}
function openCreate() {
  form.value = { ...emptyForm(), customer_id: customerId.value }
  dialogMode.value = 'create'
  formError.value = ''
  dialogVisible.value = true
}
function parseJsonField(text, label) {
  if (!text.trim()) return { ok: true, value: undefined }
  try {
    const parsed = JSON.parse(text)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return { ok: false, message: `${label}必须是 JSON 对象` }
    return { ok: true, value: parsed }
  } catch {
    return { ok: false, message: `${label}不是合法的 JSON` }
  }
}
function buildFields() {
  const fields = {}
  if (form.value.investment_experience) fields.investment_experience = form.value.investment_experience
  if (form.value.occupation.trim()) fields.occupation = form.value.occupation.trim()
  if (form.value.annual_income_range.trim()) fields.annual_income_range = form.value.annual_income_range.trim()
  // 金额字段按字符串传给服务端（Decimal），不做浮点转换
  if (String(form.value.annual_income).trim()) fields.annual_income = String(form.value.annual_income).trim()
  if (String(form.value.total_assets).trim()) fields.total_assets = String(form.value.total_assets).trim()
  const alloc = parseJsonField(form.value.asset_allocation, '资产配置')
  if (!alloc.ok) return { error: alloc.message }
  if (alloc.value !== undefined) fields.asset_allocation = alloc.value
  const pref = parseJsonField(form.value.product_preference, '产品偏好')
  if (!pref.ok) return { error: pref.message }
  if (pref.value !== undefined) fields.product_preference = pref.value
  return { fields }
}
async function save() {
  if (saving.value) return
  const built = buildFields()
  if (built.error) { formError.value = built.error; return }
  if (!Object.keys(built.fields).length) { formError.value = '请至少填写一个字段'; return }
  saving.value = true
  formError.value = ''
  const res = dialogMode.value === 'create'
    ? await api.profileCreate({ customer_id: Number(form.value.customer_id), fields: built.fields })
    : await api.profileUpdate(customerId.value, { fields: built.fields })
  saving.value = false
  if (res.code !== 200) { formError.value = `【${res.code}】${res.message}`; return }
  dialogVisible.value = false
  store.notify(dialogMode.value === 'create' ? '画像已创建' : `画像已更新 · 版本 ${res.data?.profile_version ?? ''}`)
  await load()
}
onMounted(() => { if (isCustomer.value && store.customerId) load() })
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">客户画像</span></template>
      <template #extra><el-text type="info" size="small">画像字段、正式风险等级与有效期均由服务端返回。</el-text></template>
    </el-page-header>

    <el-card shadow="never" class="mb-16" v-if="!isCustomer">
      <el-form class="row" inline style="align-items:flex-start" @submit.prevent="load">
        <CustomerSelect v-model="inputId" width="260px" placeholder="输入客户 ID（数字）" @keyup.enter="load" />
        <el-button type="primary" native-type="submit" :loading="loading">
          <Search v-if="!loading" :size="14" style="margin-right:4px" />查询画像
        </el-button>
      </el-form>
    </el-card>

    <el-alert v-if="error" class="mb-16" :type="emptyProfile ? 'warning' : 'error'" :title="error" :closable="false" show-icon />

    <el-empty v-if="!profile && !error" description="选择或输入客户后查询画像" :image-size="72" />

    <el-card v-if="emptyProfile" class="mb-16">
      <div class="row between wrap">
        <span class="small muted">该客户暂无画像或尚未完成风险测评，可引导客户先做风评；理财顾问也可以先创建画像。</span>
        <el-button v-if="isAdvisor" type="primary" @click="openCreate"><Plus :size="14" style="margin-right:4px" />创建画像</el-button>
      </div>
    </el-card>

    <template v-if="profile">
      <el-alert v-if="profile.need_manual_review" class="mb-16" type="warning" :closable="false" show-icon>
        <template #title><span class="row small"><ShieldAlert :size="14" /> 该客户需要人工复核（need_manual_review = true）</span></template>
      </el-alert>

      <el-card class="mb-16">
        <template #header><div class="between wrap">
          <h2 class="row small strong">风险等级与有效期</h2>
          <el-button v-if="isAdvisor" size="small" type="primary" plain @click="openEdit"><Pencil :size="13" style="margin-right:3px" />编辑画像</el-button>
        </div></template>
        <div class="row" style="gap:16px;flex-wrap:wrap;align-items:center">
          <div>
            <div class="tiny muted">正式风险等级</div>
            <el-tag :type="riskTagType[profile.risk_level_code] || 'info'" size="large" effect="dark" style="font-size:16px">
              {{ profile.risk_level_code || '—' }} · {{ profile.risk_level || '—' }}
            </el-tag>
          </div>
          <div>
            <div class="tiny muted">风评有效期至</div>
            <span class="strong">{{ profile.assessment_valid_until || '—' }}</span>
          </div>
          <div v-if="profile.judge_score != null">
            <div class="tiny muted">画像研判（仅员工可见）</div>
            <span class="strong">得分 {{ profile.judge_score }} · {{ profile.judge_level_code || '—' }}</span>
          </div>
        </div>
      </el-card>

      <el-card class="mb-16">
        <template #header><h2 class="row small strong">画像字段</h2></template>
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item v-for="row in infoRows" :key="row[0]" :label="row[0]">
            <span class="mono">{{ row[1] ?? '—' }}</span>
          </el-descriptions-item>
        </el-descriptions>
        <div v-for="row in dictRows" :key="row.label" class="mt-12">
          <div class="small strong mb-12">{{ row.label }}</div>
          <el-tag v-for="item in row.items" :key="item" size="small" effect="plain" style="margin:0 8px 8px 0">{{ item }}</el-tag>
        </div>
      </el-card>

      <el-card class="mb-16">
        <template #header><h2 class="row small strong">有效标签 · 共 {{ (profile.tags || []).length }} 条</h2></template>
        <el-table :data="profile.tags || []" size="small" style="width:100%">
          <el-table-column prop="tag" label="标签" width="180" />
          <el-table-column prop="value" label="内容" min-width="200" />
          <el-table-column label="来源" width="110">
            <template #default="{ row }"><el-tag size="small" :type="sourceTagType[row.source] || 'info'" effect="plain">{{ row.source }}</el-tag></template>
          </el-table-column>
          <el-table-column prop="confidence" label="置信度" width="90" align="right" />
          <template #empty><el-empty description="暂无有效标签" :image-size="56" /></template>
        </el-table>
      </el-card>

      <el-card v-if="profile.tag_conflicts && profile.tag_conflicts.length">
        <template #header><h2 class="row small strong">标签冲突记录（仅员工可见）</h2></template>
        <pre class="tiny muted" style="white-space:pre-wrap;margin:0">{{ JSON.stringify(profile.tag_conflicts, null, 2) }}</pre>
      </el-card>
    </template>

    <el-dialog v-model="dialogVisible" :title="dialogMode === 'create' ? '创建画像' : '编辑画像'" width="min(560px, 94vw)">
      <el-form label-position="top" @submit.prevent="save">
        <el-form-item v-if="dialogMode === 'create'" label="客户编号">
          <el-input :model-value="form.customer_id" disabled />
        </el-form-item>
        <el-form-item label="投资经验">
          <el-select v-model="form.investment_experience" clearable placeholder="未填写" style="width:100%">
            <el-option v-for="e in experiences" :key="e" :value="e" :label="e" />
          </el-select>
        </el-form-item>
        <el-form-item label="职业"><el-input v-model="form.occupation" maxlength="64" /></el-form-item>
        <el-form-item label="年收入区间"><el-input v-model="form.annual_income_range" maxlength="32" placeholder="例如：20-50万" /></el-form-item>
        <el-form-item label="年收入（元，按字符串原样传输）"><el-input v-model="form.annual_income" placeholder="例如：350000.00" /></el-form-item>
        <el-form-item label="总资产（元，按字符串原样传输）"><el-input v-model="form.total_assets" placeholder="例如：1200000.00" /></el-form-item>
        <el-form-item label="资产配置（JSON 对象，可选）">
          <el-input v-model="form.asset_allocation" type="textarea" :rows="3" placeholder='例如：{"现金类":"30%","固收类":"50%"}' />
        </el-form-item>
        <el-form-item label="产品偏好（JSON 对象，可选）">
          <el-input v-model="form.product_preference" type="textarea" :rows="3" placeholder='例如：{"偏好类型":"债券基金"}' />
        </el-form-item>
        <el-alert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      </el-form>
      <template #footer>
        <el-button :disabled="saving" @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">{{ saving ? '保存中…' : '保存' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.mono { font-variant-numeric: tabular-nums; }
</style>
