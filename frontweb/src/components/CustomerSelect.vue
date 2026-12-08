<script setup>
// 客户选择器（API 2.5 可选客户列表）：远程搜索下拉，显示"姓名 · 尾号 XXXX · 风险等级"。
// 范围由服务端按 Token 判定（顾问/经理名下，风控/管理员全部）；
// 客户本人与内部员工 403、接口未上线或非 200 时退回手工输入，不弹错误（台账修复追加需求）。
// 归属校验始终在服务端，这里只减少手输（OQ-37：el-select 组件，不手写下拉）。
import { ref, onMounted } from 'vue'
import api from '../api/index.js'
import { createSearchCoordinator } from '../data/customerSearch.js'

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

// 合并拉取结果：保留本地已有记录作为缓存，服务端模糊搜索可能不包含当前选中客户
function mergeRows(rows) {
  const map = new Map(customers.value.map((c) => [c.id, c]))
  for (const r of rows) map.set(r.id, r)
  return rows.map((r) => ({ ...map.get(r.id), ...r }))
}

// 竞态守卫：候选与 loading 只跟随当前最新一次查询（共享纯逻辑，测试见 tests/customerSelect.test.mjs）。
// 旧查询晚返回时被协调器丢弃，不进入 onCommit。
function commitRows(keyword, rows) {
  customers.value = mergeRows(rows)
  // 当前选中客户不在本次搜索结果中时补回，保证已绑定值始终能匹配到选项
  const selected = customers.value.find((c) => String(c.id) === String(props.modelValue))
  if (selected && keyword && !rows.some((r) => r.id === selected.id)) {
    customers.value = [selected, ...customers.value]
  }
}
const coordinator = createSearchCoordinator({
  fetcher: fetchCustomers,
  onCommit: commitRows,
  onState: (loading) => { searching.value = loading },
})

onMounted(async () => {
  // 初次拉取单独走一次（需要区分接口不可用 → 退回手输），不进协调器；
  // 此后远程搜索统一由协调器保证最新性。
  const rows = await fetchCustomers()
  if (rows === null) {
    mode.value = 'manual'
    return
  }
  customers.value = rows
  mode.value = 'ready'
})

// 与初始无关键字拉取一致的空搜索不重复请求（避免展开下拉瞬间列表被整体替换，
// 首次点击落在被换掉的选项 DOM 上导致选择被吞）；挂载时已按空关键字拉过一次，初始即视为 ''
let lastKeyword = ''

// el-select remote 搜索：keyword 按姓名或手机尾号模糊匹配（服务端），防抖 300ms
function onSearch(keyword) {
  if (mode.value !== 'ready') return
  const kw = String(keyword || '').trim()
  // 选中后组件会用选项 label 回填输入框并触发一次搜索：与当前选中项 label/编号一致的查询跳过，
  // 防止选项列表被清空导致绑定值匹配不到任何选项
  const selected = customers.value.find((c) => String(c.id) === String(props.modelValue))
  if (selected && (kw === selectedLabel(selected) || kw === String(selected.id))) return
  if (kw === '' && lastKeyword === '') return
  clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => {
    lastKeyword = kw
    coordinator.search(kw)
  }, 300)
}

// 无姓名或姓名被掩码的测试客户（如专用压测账号）退回"客户 #编号"，
// 保证下拉展示与 label 一致且包含全部可得信息
function displayName(c) {
  return c.name && c.name.trim() ? c.name : `客户 #${c.id}`
}

function selectedLabel(c) {
  const parts = [displayName(c)]
  if (c.phoneTail) parts.push(`尾号 ${c.phoneTail}`)
  if (c.riskLevelCode) parts.push(c.riskLevelCode)
  parts.push(`编号 ${c.id}`)
  return parts.join(' · ')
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
      <el-option v-for="c in customers" :key="c.id" :value="String(c.id)" :label="selectedLabel(c)">
        <span>{{ selectedLabel(c) }}</span>
      </el-option>
    </el-select>
    <div v-if="mode === 'manual'" class="tiny muted" style="margin-top:4px">客户列表接口不可用，请直接键入客户编号；归属由服务端校验。</div>
  </div>
</template>
