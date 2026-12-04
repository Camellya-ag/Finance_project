<script setup>
import { ref, onMounted, watch } from 'vue'
import { PackageOpen, Search, X, ShieldCheck } from 'lucide-vue-next'
import api, { USE_MOCK } from '../api/index.js'
import { store } from '../store.js'

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const loading = ref(false)
const error = ref('')
const detail = ref(null)
const checking = ref(false)
const result = ref(null)
const customerId = ref(store.role === 'customer' ? store.customerId : '')
const filters = ref({ keyword: '', product_type: '', risk_level: '', status: '' })
const types = USE_MOCK ? ['货币型', '债券型', '混合型', '股票型', '现金管理', '国债', 'QDII'] : ['货币基金', '债券基金', '混合基金', '股票基金', '银行理财', '保险产品', '信托产品', '结构性存款']
const reasons = {
  LEVEL_EXCEEDED: '产品风险等级高于客户可购买的最高等级',
  ASSESSMENT_EXPIRED: '风险测评已过期，请重新测评',
  ASSESSMENT_MISSING: '请先完成风险测评',
  MANUAL_REVIEW: '客户年龄不在 18–80 周岁之间，需人工审核',
  INCOME_ASSET_LIMIT: '无收入且资产不足 1 万元，只能购买 R1–R2 产品',
  PRODUCT_NOT_ON_SALE: '产品当前不在售',
}
function showError(res) {
  error.value = `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`
}
function normalize(p) {
  return USE_MOCK ? {
    ...p, id: p.code, product_code: p.code, product_name: p.name,
    product_type: p.type, risk_level: p.risk, expected_return: p.return,
    min_amount: p.min, status: p.status || '在售',
  } : p
}
let listRequest = 0
async function load() {
  const current = ++listRequest
  loading.value = true
  error.value = ''
  const query = { ...filters.value, page: page.value, page_size: pageSize.value }
  if (USE_MOCK) { query.risk = query.risk_level; query.type = query.product_type }
  const res = await api.products(query)
  if (current !== listRequest) return
  loading.value = false
  if (res.code !== 200) { showError(res); items.value = []; total.value = 0; return }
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
  detail.value = null
  result.value = null
}
async function open(p) {
  close()
  const current = ++detailRequest
  error.value = ''
  const res = await api.product(p.id)
  if (current !== detailRequest) return
  if (res.code !== 200) { showError(res); return }
  detail.value = normalize(res.data)
}
async function check() {
  if (!detail.value || checking.value) return
  const id = USE_MOCK ? customerId.value : Number(customerId.value)
  if (!id || (!USE_MOCK && (!Number.isSafeInteger(id) || id < 1))) {
    error.value = '请输入有效的客户 ID；服务端将检查客户归属。'
    return
  }
  const current = ++checkRequest
  const productId = detail.value.id
  const selectedCustomer = String(customerId.value)
  checking.value = true
  error.value = ''
  result.value = null
  const res = await api.suitabilityCheck({ customer_id: id, product_id: productId })
  if (current !== checkRequest || productId !== detail.value?.id || selectedCustomer !== String(customerId.value)) return
  checking.value = false
  if (res.code !== 200 && res.code !== 1005) { showError(res); return }
  result.value = { ...res.data, code: res.code, message: res.message }
}
watch(customerId, () => { ++checkRequest; checking.value = false; result.value = null }, { flush: 'sync' })
onMounted(load)
</script>

<template>
  <div>
    <div class="page-heading">
      <div><h1 class="page-title">产品目录与适当性检查</h1><p class="page-desc">查看产品资料，适当性结论由服务端返回。</p></div>
      <PackageOpen :size="24" />
    </div>
    <div v-if="error" role="alert" class="notice red mb-16">{{ error }}</div>
    <form class="card card-pad row mb-16" style="flex-wrap:wrap" @submit.prevent="search">
      <input v-model="filters.keyword" maxlength="64" placeholder="产品名称、代码或基金经理" aria-label="产品关键字" />
      <select v-model="filters.product_type" aria-label="产品类型"><option value="">全部类型</option><option v-for="t in types" :key="t">{{ t }}</option></select>
      <select v-model="filters.risk_level" aria-label="产品风险等级"><option value="">全部风险等级</option><option v-for="r in ['R1','R2','R3','R4','R5']" :key="r">{{ r }}</option></select>
      <select v-model="filters.status" aria-label="产品状态"><option value="">全部状态</option><option v-for="s in ['在售','暂停','到期','清盘']" :key="s">{{ s }}</option></select>
      <button class="btn btn-primary" :disabled="loading"><Search :size="14" /> 筛选</button>
    </form>
    <section class="card" style="overflow:auto">
      <table class="table">
        <thead><tr><th>产品</th><th>类型</th><th>风险等级</th><th>预期年化</th><th>起投金额（元）</th><th>状态</th><th>操作</th></tr></thead>
        <tbody><tr v-for="p in items" :key="p.id">
          <td>{{ p.product_name }}<div class="tiny muted">{{ p.product_code }}</div></td><td>{{ p.product_type }}</td>
          <td>{{ p.risk_level }}</td><td>{{ p.expected_return == null ? '—' : `${p.expected_return}${String(p.expected_return).includes('%') ? '' : '%'}` }}</td>
          <td>{{ p.min_amount }}</td><td>{{ p.status }}</td><td><button class="btn btn-sm" @click="open(p)">详情与适当性</button></td>
        </tr></tbody>
      </table>
      <div v-if="!items.length" class="empty">{{ loading ? '正在加载产品…' : '暂无产品' }}</div>
      <div class="row between card-pad">
        <span>共 {{ total }} 款 · 第 {{ page }} 页</span>
        <div class="row"><button class="btn btn-sm" :disabled="page <= 1 || loading" @click="page--; load()">上一页</button><button class="btn btn-sm" :disabled="page * pageSize >= total || loading" @click="page++; load()">下一页</button></div>
      </div>
    </section>
    <div v-if="detail" class="overlay" @click.self="close">
      <section class="modal" role="dialog" aria-modal="true" aria-labelledby="product-title">
        <div class="modal-head"><b id="product-title">{{ detail.product_name }}</b><button class="btn btn-sm" aria-label="关闭产品详情" @click="close"><X :size="14" /></button></div>
        <div class="modal-body">
          <div v-for="row in [['产品代码', detail.product_code], ['类型', detail.product_type], ['风险等级', detail.risk_level], ['状态', detail.status], ['起投金额（元）', detail.min_amount], ['期限（天）', detail.term_days === 0 ? '活期' : detail.term_days], ['基金经理', detail.fund_manager], ['净值', detail.nav], ['净值日期', detail.nav_date], ['申购费率（%）', detail.purchase_fee_rate], ['赎回费率（%）', detail.redeem_fee_rate]]" :key="row[0]" class="kv"><span>{{ row[0] }}</span><span>{{ row[1] ?? '—' }}</span></div>
          <div class="notice mt-16">适当性检查仅供核验，不办理申购。员工仅能检查授权范围内的客户。</div>
          <label class="row mt-16">客户 ID <input v-model="customerId" :disabled="store.role === 'customer'" aria-label="适当性客户ID" /></label>
          <button class="btn btn-primary mt-12" :disabled="checking" @click="check"><ShieldCheck :size="14" /> {{ checking ? '检查中…' : '检查适当性' }}</button>
          <div v-if="error" role="alert" class="notice red mt-12">{{ error }}</div>
          <div v-if="result" class="notice mt-12" :class="result.is_suitable ? '' : 'red'" style="display:block" data-testid="suitability-result">
            <b>【{{ result.code }}】{{ result.is_suitable ? '适当性检查通过' : '适当性检查未通过' }}</b>
            <p v-if="result.reason_code">{{ reasons[result.reason_code] || result.message }}（{{ result.reason_code }}）</p>
            <div>客户等级：{{ result.risk_level_match?.customer_level ?? '—' }} · 最高可购：{{ result.risk_level_match?.max_allowed ?? '—' }} · 产品等级：{{ result.risk_level_match?.product_level ?? '—' }}</div>
            <div>需风险揭示：{{ result.need_disclosure ? '是' : '否' }} · 规则版本：{{ result.rule_version }}</div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
