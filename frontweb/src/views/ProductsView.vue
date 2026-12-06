<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { Search, ShieldCheck } from 'lucide-vue-next'
import api, { USE_MOCK } from '../api/index.js'
import { store } from '../store.js'

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const loading = ref(false)
// 列表错误与弹窗内检查错误分开，避免弹窗里的 403 在页面级再显示一次
const listError = ref('')
const checkError = ref('')
const detail = ref(null)
const detailLoading = ref(false)
const dialogVisible = ref(false)
const checking = ref(false)
const result = ref(null)
const customerId = ref(store.role === 'customer' ? store.customerId : '')
// OQ-38：内部员工（analyst）的产品目录不做适当性检查，不显示检查入口；真正的权限判定仍在后端。
const canCheckSuitability = computed(() => store.role !== 'analyst')
const filters = ref({ keyword: '', product_type: '', risk_level: '', status: '' })
const types = USE_MOCK ? ['货币型', '债券型', '混合型', '股票型', '现金管理', '国债', 'QDII'] : ['货币基金', '债券基金', '混合基金', '股票基金', '银行理财', '保险产品', '信托产品', '结构性存款']
const riskTagType = { R1: 'success', R2: 'primary', R3: 'warning', R4: 'danger', R5: 'danger' }
const reasons = {
  LEVEL_EXCEEDED: '产品风险等级高于客户可购买的最高等级',
  ASSESSMENT_EXPIRED: '风险测评已过期，请重新测评',
  ASSESSMENT_MISSING: '请先完成风险测评',
  MANUAL_REVIEW: '客户年龄不在 18–80 周岁之间，需人工审核',
  INCOME_ASSET_LIMIT: '无收入且资产不足 1 万元，只能购买 R1–R2 产品',
  PRODUCT_NOT_ON_SALE: '产品当前不在售',
}
function formatError(res) {
  return `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`
}
function formatReturn(v) {
  return v == null ? '—' : `${v}${String(v).includes('%') ? '' : '%'}`
}
function normalize(p) {
  return USE_MOCK ? {
    ...p, id: p.code, product_code: p.code, product_name: p.name,
    product_type: p.type, risk_level: p.risk, expected_return: p.return,
    min_amount: p.min, status: p.status || '在售',
  } : p
}
const detailRows = computed(() => {
  if (!detail.value) return []
  const d = detail.value
  return [
    ['产品代码', d.product_code], ['类型', d.product_type], ['风险等级', d.risk_level],
    ['状态', d.status], ['起投金额（元）', d.min_amount],
    ['期限（天）', d.term_days === 0 ? '活期' : d.term_days], ['基金经理', d.fund_manager],
    ['净值', d.nav], ['净值日期', d.nav_date],
    ['申购费率（%）', d.purchase_fee_rate], ['赎回费率（%）', d.redeem_fee_rate],
  ]
})
let listRequest = 0
async function load() {
  const current = ++listRequest
  loading.value = true
  listError.value = ''
  const query = { ...filters.value, page: page.value, page_size: pageSize.value }
  if (USE_MOCK) { query.risk = query.risk_level; query.type = query.product_type }
  const res = await api.products(query)
  if (current !== listRequest) return
  loading.value = false
  if (res.code !== 200) { listError.value = formatError(res); items.value = []; total.value = 0; return }
  items.value = (res.data?.items || []).map(normalize)
  total.value = res.data?.total || 0
}
function search() { page.value = 1; load() }
let detailRequest = 0
let checkRequest = 0
function close() {
  ++detailRequest
  ++checkRequest
  checking.value = false
  detailLoading.value = false
  detail.value = null
  result.value = null
  checkError.value = ''
}
async function open(p) {
  ++checkRequest
  checking.value = false
  detail.value = null
  result.value = null
  checkError.value = ''
  detailLoading.value = true
  dialogVisible.value = true
  const current = ++detailRequest
  const res = await api.product(p.id)
  if (current !== detailRequest) return
  detailLoading.value = false
  if (res.code !== 200) { checkError.value = formatError(res); return }
  detail.value = normalize(res.data)
}
async function check() {
  if (!detail.value || checking.value) return
  const id = USE_MOCK ? customerId.value : Number(customerId.value)
  if (!id || (!USE_MOCK && (!Number.isSafeInteger(id) || id < 1))) {
    checkError.value = '请输入有效的客户 ID；服务端将检查客户归属。'
    return
  }
  const current = ++checkRequest
  const productId = detail.value.id
  const selectedCustomer = String(customerId.value)
  checking.value = true
  checkError.value = ''
  result.value = null
  const res = await api.suitabilityCheck({ customer_id: id, product_id: productId })
  if (current !== checkRequest || productId !== detail.value?.id || selectedCustomer !== String(customerId.value)) return
  checking.value = false
  if (res.code !== 200 && res.code !== 1005) { checkError.value = formatError(res); return }
  result.value = { ...res.data, code: res.code, message: res.message }
}
watch(customerId, () => { ++checkRequest; checking.value = false; result.value = null }, { flush: 'sync' })
onMounted(load)
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">产品目录与适当性检查</span></template>
      <template #extra><el-text type="info" size="small">查看产品资料，适当性结论由服务端返回。</el-text></template>
    </el-page-header>
    <el-alert v-if="listError" class="mb-16" type="error" :title="listError" :closable="false" show-icon />
    <el-card shadow="never" class="mb-16"><el-form class="filter-bar" inline @submit.prevent="search">
      <el-form-item>
        <el-input
          v-model="filters.keyword"
          maxlength="64"
          placeholder="产品名称、代码或基金经理"
          aria-label="产品关键字"
          clearable
          style="width: 220px"
          @keyup.enter="search"
        />
      </el-form-item>
      <el-form-item>
        <el-select v-model="filters.product_type" placeholder="全部类型" aria-label="产品类型" clearable style="width: 140px">
          <el-option v-for="t in types" :key="t" :value="t" :label="t" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-select v-model="filters.risk_level" placeholder="全部风险等级" aria-label="产品风险等级" clearable style="width: 130px">
          <el-option v-for="r in ['R1','R2','R3','R4','R5']" :key="r" :value="r" :label="r" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-select v-model="filters.status" placeholder="全部状态" aria-label="产品状态" clearable style="width: 110px">
          <el-option v-for="s in ['在售','暂停','到期','清盘']" :key="s" :value="s" :label="s" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" native-type="submit" :loading="loading"><Search :size="14" style="margin-right:4px" />筛选</el-button>
      </el-form-item>
    </el-form></el-card>
    <el-card>
      <el-table v-loading="loading" :data="items" style="width: 100%">
        <el-table-column label="产品" min-width="200">
          <template #default="{ row }">
            {{ row.product_name }}
            <div class="tiny muted mono">{{ row.product_code }}</div>
          </template>
        </el-table-column>
        <el-table-column prop="product_type" label="类型" width="110" />
        <el-table-column label="风险等级" width="90">
          <template #default="{ row }">
            <el-tag :type="riskTagType[row.risk_level] || 'info'" size="small" effect="light">{{ row.risk_level }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="预期年化" width="100" align="right">
          <template #default="{ row }"><span class="num">{{ formatReturn(row.expected_return) }}</span></template>
        </el-table-column>
        <el-table-column label="起投金额（元）" width="130" align="right">
          <template #default="{ row }"><span class="num">{{ row.min_amount }}</span></template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="80">
          <template #default="{ row }">
            <el-tag :type="row.status === '在售' ? 'success' : 'info'" size="small" effect="plain">{{ row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <el-button size="small" @click="open(row)">{{ canCheckSuitability ? '详情与适当性' : '详情' }}</el-button>
          </template>
        </el-table-column>
        <template #empty><el-empty :description="loading ? '正在加载产品…' : '暂无产品'" :image-size="64" /></template>
      </el-table>
      <div class="row between mt-16">
        <span class="small muted">共 {{ total }} 款</span>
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

    <el-dialog
      v-model="dialogVisible"
      :title="detail?.product_name || '产品详情'"
      width="min(520px, 94vw)"
      @close="close"
    >
      <div v-loading="detailLoading">
        <template v-if="detail">
          <el-descriptions :column="1" border size="small">
            <el-descriptions-item v-for="row in detailRows" :key="row[0]" :label="row[0]">
              <span class="num">{{ row[1] ?? '—' }}</span>
            </el-descriptions-item>
          </el-descriptions>
          <template v-if="canCheckSuitability">
            <el-alert class="mt-16" type="info" :closable="false" show-icon
              title="适当性检查仅供核验，不办理申购。员工仅能检查授权范围内的客户。" />
            <div class="row mt-16">
              <span class="small strong" style="flex:0 0 auto">客户 ID</span>
              <el-input
                v-model="customerId"
                :disabled="store.role === 'customer'"
                aria-label="适当性客户ID"
                style="width: 180px"
              />
              <el-button type="primary" :loading="checking" @click="check">
                <ShieldCheck v-if="!checking" :size="14" style="margin-right:4px" />{{ checking ? '检查中…' : '检查适当性' }}
              </el-button>
            </div>
          </template>
        </template>
        <el-alert v-if="checkError" class="mt-12" type="error" :title="checkError" :closable="false" show-icon />
        <el-alert
          v-if="result"
          class="mt-12 suit-result"
          :type="result.is_suitable ? 'success' : 'error'"
          :closable="false"
          show-icon
          data-testid="suitability-result"
        >
          <template #title>【{{ result.code }}】{{ result.is_suitable ? '适当性检查通过' : '适当性检查未通过' }}</template>
          <template #default>
            <p v-if="result.reason_code" style="margin:4px 0">{{ reasons[result.reason_code] || result.message }}（{{ result.reason_code }}）</p>
            <div>客户等级：{{ result.risk_level_match?.customer_level ?? '—' }} · 最高可购：{{ result.risk_level_match?.max_allowed ?? '—' }} · 产品等级：{{ result.risk_level_match?.product_level ?? '—' }}</div>
            <div>需风险揭示：{{ result.need_disclosure ? '是' : '否' }} · 规则版本：{{ result.rule_version }}</div>
          </template>
        </el-alert>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.filter-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 0; }
.filter-bar :deep(.el-form-item) { margin-right: 12px; margin-bottom: 0; }
.suit-result :deep(.el-alert__content) { width: 100%; }
.num { font-variant-numeric: tabular-nums; font-weight: 600; color: var(--navy-800); }
</style>
