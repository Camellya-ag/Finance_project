<script setup>
// 客户选择器（API 2.5 可选客户列表）：远程搜索下拉，显示"姓名 · 尾号 XXXX · 风险等级"。
// 范围由服务端按 Token 判定（顾问/经理名下，风控/管理员全部）；
// 客户本人与内部员工 403、接口未上线或非 200 时退回手工输入，不弹错误（台账修复追加需求）。
// 归属校验始终在服务端，这里只减少手输（OQ-37：el-select 组件，不手写下拉）。
import { ref, onMounted } from 'vue'
import api from '../api/index.js'

const props = defineProps({
  modelValue: { type: [Number, String], default: '' },
  placeholder: { type: String, default: '选择或输入客户编号' },
  width: { type: String, default: '240px' },
})
const emit = defineEmits(['update:modelValue'])

const customers = ref([])
// 'loading' 初次拉取中；'ready' 接口可用（哪怕结果为空）；'manual' 接口不可用，退回手工输入
const mode = ref('loading')
const searching = ref(false)
let debounceTimer = null

async function fetchCustomers(keyword = '') {
  const res = await api.customers({ keyword: keyword || undefined, page: 1, page_size: 50 })
  if (res?.code !== 200) return null
  return (res.data?.items || []).map((c) => ({
    id: Number(c.customer_id),
    name: c.name || '',
    phoneTail: c.phone_tail || '',
    riskLevelCode: c.risk_level_code || '',
    hasProfile: Boolean(c.has_profile),
  })).filter((c) => Number.isInteger(c.id) && c.id >= 1)
}

onMounted(async () => {
  const rows = await fetchCustomers()
  if (rows === null) {
    mode.value = 'manual'
    return
  }
  customers.value = rows
  mode.value = 'ready'
})

// el-select remote 搜索：keyword 按姓名或手机尾号模糊匹配（服务端），防抖 300ms
function onSearch(keyword) {
  if (mode.value !== 'ready') return
  clearTimeout(debounceTimer)
  debounceTimer = setTimeout(async () => {
    searching.value = true
    const rows = await fetchCustomers(String(keyword || '').trim())
    searching.value = false
    if (rows !== null) customers.value = rows
  }, 300)
}

function onInput(v) {
  // 手工键入的数字编号透传，由调用方按数字校验；下拉选中的是编号本身。
  // allow-create 对非数字输入会生成"伪选项"：若与某个客户姓名完全一致则映射为该客户编号，
  // 否则不透传——把姓名文本当客户编号会让调用方报"请输入有效的客户 ID"。
  if (v === '' || v == null) {
    emit('update:modelValue', v)
    return
  }
  const s = String(v).trim()
  if (/^\d+$/.test(s)) {
    emit('update:modelValue', s)
    return
  }
  const hit = customers.value.find((c) => c.name === s)
  if (hit) emit('update:modelValue', String(hit.id))
}
</script>

<template>
  <div class="customer-select" :style="{ width }">
    <el-select
      :model-value="modelValue"
      filterable
      remote
      :remote-method="onSearch"
      allow-create
      clearable
      :placeholder="mode === 'ready' ? '选择客户（姓名或尾号搜索）' : placeholder"
      style="width:100%"
      :loading="mode === 'loading' || searching"
      @update:model-value="onInput"
    >
      <el-option v-for="c in customers" :key="c.id" :value="String(c.id)" :label="`${c.name || '客户'} · ${c.id}`">
        <span>{{ c.name || '客户' }}<template v-if="c.phoneTail"> · 尾号 {{ c.phoneTail }}</template><template v-if="c.riskLevelCode"> · {{ c.riskLevelCode }}</template></span>
        <span class="tiny muted" style="float:right">{{ c.id }}</span>
      </el-option>
    </el-select>
    <div v-if="mode === 'manual'" class="tiny muted" style="margin-top:4px">客户列表接口不可用，请直接键入客户编号；归属由服务端校验。</div>
  </div>
</template>
