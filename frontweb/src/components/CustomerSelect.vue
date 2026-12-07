<script setup>
// 客户选择器：优先从服务端拉取"当前身份有权查看的客户"下拉（GET /customer/list，
// 顾问/经理为名下客户，风控/管理员为全部），接口未上线或失败时退回手工输入编号。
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
// 'loading' 拉取中；'ready' 有下拉数据；'manual' 接口不可用/无数据，退回手工输入
const mode = ref('loading')

onMounted(async () => {
  const res = await api.customers({ page: 1, page_size: 200 })
  // 宽容解析：items 里客户编号取 customer_id 或 id，姓名取 real_name 或 name
  const items = res?.code === 200 ? (res.data?.items || res.data || []) : []
  const rows = (Array.isArray(items) ? items : [])
    .map((c) => ({
      id: Number(c.customer_id ?? c.id),
      name: c.real_name || c.name || '',
      level: c.customer_level || '',
    }))
    .filter((c) => Number.isInteger(c.id) && c.id >= 1)
  customers.value = rows
  mode.value = rows.length ? 'ready' : 'manual'
})

function onInput(v) {
  // 手工键入的值透传，由调用方按数字校验；下拉选中的是编号本身
  emit('update:modelValue', v)
}
</script>

<template>
  <div class="customer-select" :style="{ width }">
    <el-select
      :model-value="modelValue"
      filterable
      allow-create
      clearable
      :placeholder="mode === 'ready' ? '选择客户（可输入编号或姓名筛选）' : placeholder"
      style="width:100%"
      :loading="mode === 'loading'"
      @update:model-value="onInput"
    >
      <el-option v-for="c in customers" :key="c.id" :value="String(c.id)" :label="`${c.id} · ${c.name || '客户'}`">
        <span>{{ c.id }} · {{ c.name || '客户' }}</span>
        <span v-if="c.level" class="tiny muted" style="float:right">{{ c.level }}</span>
      </el-option>
    </el-select>
    <div v-if="mode === 'manual'" class="tiny muted" style="margin-top:4px">客户列表接口不可用，请直接键入客户编号；归属由服务端校验。</div>
  </div>
</template>
