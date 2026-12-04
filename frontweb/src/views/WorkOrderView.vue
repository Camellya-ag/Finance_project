<script setup>
import { computed, ref, onMounted } from 'vue'
import {
  ClipboardList, Search, X, ShieldCheck, ArrowRight, Clock3,
  CheckCircle2, Send, Filter, Plus, Ban,
} from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store'

// 展示用常量：列表状态与手工工单类型；流转合法性由 api.workOrderUpdate 后端返回为准
const WORK_ORDER_STATUS = ['待处理', '处理中', '待审核', '已完成', '已驳回']
const MANUAL_ORDER_TYPES = ['投诉建议', '风评重做']
// 仅用于渲染 action 按钮；后端负责校验当前角色/状态是否允许
const ACTION_CATALOG = [
  { action: 'assign', label: '分派', from: '待处理', to: '处理中' },
  { action: 'submit', label: '提交审核', from: '处理中', to: '待审核' },
  { action: 'request_info', label: '补充材料', from: '处理中', to: '处理中' },
  { action: 'approve', label: '审核通过', from: '待审核', to: '已完成' },
  { action: 'reject', label: '驳回', from: '待审核', to: '已驳回' },
  { action: 'send_back', label: '退回处理', from: '待审核', to: '处理中' },
  { action: 'resubmit', label: '重新提交', from: '已驳回', to: '待处理' },
]

const orders = ref([])
const toList = (data) => Array.isArray(data) ? data : (data?.items || [])

// 统一错误提示：覆盖 400/401/403/404/500 与业务码 1001–1005；401 由 API 层统一跳登录。
function apiFailed(res) {
  if (!res || res.code === 200) return false
  if (res.network_error) {
    store.notify(`网络异常：${res.message || '请稍后重试'} · trace_id: ${res.trace_id || '—'}`, 'error')
  } else {
    store.notify(`【${res.code || 500}】${res.message || '请求失败'} · trace_id: ${res.trace_id || '—'}`, 'error')
  }
  return true
}

async function loadOrders() {
  const res = await api.workOrders({ page_size: 100 })
  if (apiFailed(res)) return
  orders.value = toList(res.data)
  // 与风控页共享同一份响应式副本，供跨页演示同步
  store.workOrders = orders.value
}

onMounted(loadOrders)

const keyword = ref('')
const statusFilter = ref('全部')
const priorityFilter = ref('全部')
const selected = ref(null)
const note = ref('')
const createOpen = ref(false)
const form = ref({ type: MANUAL_ORDER_TYPES[0], customerId: '', priority: '普通', content: '' })
const formError = ref('')

const userName = computed(() => store.user?.name || '')
// 列表范围：顾问/客户经理看名下客户或指派给自己的；风控专员只看可疑交易上报；管理员看全部
const scopedOrders = computed(() => {
  const role = store.role
  if (role === 'admin') return orders.value
  if (role === 'risk') return orders.value.filter((o) => o.subType === '可疑交易上报')
  if (role === 'advisor' || role === 'manager') {
    return orders.value.filter((o) => store.ownedCustomerIds.includes(o.customerId) || o.handler === userName.value)
  }
  return []
})

const statusCounts = computed(() => WORK_ORDER_STATUS.map((s) => ({
  label: s, count: scopedOrders.value.filter((o) => o.status === s).length,
})))

const filtered = computed(() => scopedOrders.value.filter((o) =>
  (statusFilter.value === '全部' || o.status === statusFilter.value) &&
  (priorityFilter.value === '全部' || o.priority === priorityFilter.value) &&
  (!keyword.value || `${o.id}${o.title}${o.customer}${o.handler}`.includes(keyword.value))))

// 7 条 action 的目录仅用于按钮展示；后端是状态机的唯一权威
const actions = computed(() => selected.value && !selected.value.systemClosed ? ACTION_CATALOG : [])

// 原 .tag-* 色调映射为 el-tag type：red→danger、amber→warning、blue→primary、green→success、purple/gray→info
const priorityTone = (p) => p === '特急' ? 'danger' : p === '紧急' ? 'warning' : 'info'
const statusTone = (s) => s === '已完成' ? 'success' : s === '已驳回' ? 'danger' : s === '待审核' ? 'info' : s === '处理中' ? 'primary' : 'warning'

function publish(type, payload) {
  try {
    store.publishEvent(type, payload)
  } catch {
    store.events.unshift({
      time: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
      event_type: type, event: type, payload, trace_id: `tr-${Date.now()}`,
    })
  }
}

async function doAction(rule) {
  if (!selected.value) return
  const from = selected.value.status
  const res = await api.workOrderUpdate(selected.value.id, {
    action: rule.action, role: store.role, handler: userName.value, note: note.value.trim(),
  })
  if (apiFailed(res)) {
    store.recordAudit('workorder_transition_denied', { id: selected.value.id, action: rule.action }, res.message, String(res.code))
    return
  }
  const updated = res.data
  const idx = orders.value.findIndex((o) => o.id === updated.id)
  if (idx >= 0) orders.value[idx] = updated
  selected.value = updated
  note.value = ''
  store.recordAudit('workorder_transition', { id: updated.id, action: rule.action }, res.message)
  publish('work_order_change', { order_id: updated.id, old_status: from, new_status: updated.status })
  store.notify(`${updated.id}：${res.message}`)
}

// 演示非法迁移：由后端返回 400，页面只展示 code / message / trace_id
async function testIllegal() {
  if (!selected.value) return
  const illegal = ACTION_CATALOG.find((t) => t.from !== selected.value.status) || ACTION_CATALOG[0]
  const res = await api.workOrderUpdate(selected.value.id, {
    action: illegal.action, role: store.role, handler: userName.value, note: note.value.trim(),
  })
  store.notify(`【${res.code}】${res.message} · trace_id: ${res.trace_id || '—'}`, 'error')
  store.recordAudit('workorder_transition_denied', { id: selected.value.id, action: illegal.action }, res.message, String(res.code))
}

function openCreate() {
  form.value = {
    type: MANUAL_ORDER_TYPES[0],
    customerId: store.visibleCustomers[0]?.id || '',
    priority: '普通', content: '',
  }
  formError.value = ''
  createOpen.value = true
}

function demoIllegalType() {
  formError.value = '400：申购、赎回、转账、信息变更与可疑交易上报由系统生成，手工创建返回 400'
}

async function createOrder() {
  const f = form.value
  // 表单必填与身份范围校验；工单主体由 api.workorderCreate 创建并返回
  if (!MANUAL_ORDER_TYPES.includes(f.type)) {
    formError.value = '400：手工创建仅支持「投诉建议」「风评重做」'
    return
  }
  if (!f.customerId || !f.content.trim()) {
    formError.value = '400：请选择客户并填写业务内容'
    return
  }
  if (!store.canOperate(f.customerId)) {
    formError.value = '403：非名下客户，无权为其创建工单'
    return
  }
  const cust = store.visibleCustomers.find((c) => c.id === f.customerId)
  const time = new Date().toLocaleString('zh-CN', { hour12: false }).replace(/\//g, '-')
  const res = await api.workorderCreate({
    title: `${f.type} · ${cust?.name || f.customerId}`, type: f.type, subType: f.type,
    customer: cust?.name || f.customerId, customerId: f.customerId, priority: f.priority,
    handler: '待分派', submitter: userName.value, source: '手工创建', desc: f.content.trim(),
  })
  if (apiFailed(res)) {
    formError.value = `【${res.code}】${res.message} · trace_id: ${res.trace_id || '—'}`
    return
  }
  const order = res.data
  order.flow_log = [{ time, from: '', to: '待处理', action: 'create', role: store.role, user: userName.value, note: f.content.trim() }]
  orders.value.unshift(order)
  publish('work_order_change', { order_id: order.id, old_status: '', new_status: '待处理' })
  store.recordAudit('workorder_create', { id: order.id, type: f.type, customerId: f.customerId }, '手工创建工单成功')
  createOpen.value = false
  store.notify(`${order.id} 已创建（${f.type}）`)
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">工单中心</h1>
        <p class="page-desc">7 条合法迁移 · 角色受限 · 操作留痕 · 演示简化不涉及真实监管报送</p>
      </div>
      <div class="page-actions">
        <el-tag size="small" type="info" effect="plain"><Filter :size="12" style="margin-right:3px" /> 当前可见 {{ scopedOrders.length }} 张</el-tag>
        <el-button type="primary" @click="openCreate"><Plus :size="14" style="margin-right:3px" /> 手工创建工单</el-button>
      </div>
    </div>

    <div class="grid status-grid mb-16">
      <div v-for="s in statusCounts" :key="s.label" class="card status-card" :class="{ active: statusFilter === s.label }" @click="statusFilter = statusFilter === s.label ? '全部' : s.label">
        <div class="status-label">{{ s.label }}</div>
        <div class="status-count">{{ s.count }}</div>
        <div class="progress mt-8"><i :style="{ width: Math.min(s.count / 3 * 100, 100) + '%' }"></i></div>
      </div>
    </div>

    <section class="card">
      <div class="card-head">
        <h3 class="card-title"><ClipboardList :size="15" /> 工单列表</h3>
        <div class="row" style="gap:8px">
          <el-input v-model="keyword" placeholder="搜索工单号 / 标题 / 客户" clearable style="width:220px">
            <template #prefix><Search :size="14" /></template>
          </el-input>
          <el-select v-model="priorityFilter" style="width:110px">
            <el-option value="全部" label="全部" /><el-option value="特急" label="特急" /><el-option value="紧急" label="紧急" /><el-option value="普通" label="普通" />
          </el-select>
        </div>
      </div>
      <el-table :data="filtered" style="width:100%" row-class-name="clickable-row" @row-click="(row) => { selected = row }">
        <el-table-column label="工单号" width="130">
          <template #default="{ row }"><span class="mono">{{ row.id }}</span></template>
        </el-table-column>
        <el-table-column label="标题" min-width="180">
          <template #default="{ row }"><div class="strong">{{ row.title }}</div><div class="tiny muted mt-8">来源 {{ row.source }}</div></template>
        </el-table-column>
        <el-table-column label="类型" width="110">
          <template #default="{ row }"><span class="small">{{ row.type }}</span></template>
        </el-table-column>
        <el-table-column label="客户" width="90">
          <template #default="{ row }"><span class="small">{{ row.customer }}</span></template>
        </el-table-column>
        <el-table-column label="优先级" width="80">
          <template #default="{ row }"><el-tag size="small" :type="priorityTone(row.priority)">{{ row.priority }}</el-tag></template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }"><el-tag size="small" :type="statusTone(row.status)">{{ row.status }}</el-tag></template>
        </el-table-column>
        <el-table-column label="处理人" width="90">
          <template #default="{ row }"><span class="small">{{ row.handler }}</span></template>
        </el-table-column>
        <el-table-column label="创建时间" width="150">
          <template #default="{ row }"><span class="small">{{ row.created }}</span></template>
        </el-table-column>
        <el-table-column label="" width="46">
          <template #default><ArrowRight :size="14" color="#94a3b8" /></template>
        </el-table-column>
        <template #empty>没有符合条件的工单</template>
      </el-table>
    </section>

    <el-drawer :model-value="Boolean(selected)" :with-header="false" size="min(520px, 100%)" @update:model-value="(v) => { if (!v) selected = null }">
      <template v-if="selected">
        <div class="drawer-head">
          <div>
            <div class="row" style="gap:8px"><b style="font-size:15px;color:var(--navy-900)">{{ selected.id }}</b><el-tag size="small" :type="statusTone(selected.status)">{{ selected.status }}</el-tag></div>
            <div class="tiny muted mt-8">{{ selected.type }} · 创建于 {{ selected.created }}</div>
          </div>
          <el-button circle size="small" aria-label="关闭工单详情" @click="selected = null"><X :size="14" /></el-button>
        </div>
        <div class="drawer-body">
          <h3 style="font-size:16px;margin:0 0 12px;color:var(--navy-900)">{{ selected.title }}</h3>
          <div class="kv"><span>客户</span><span>{{ selected.customer }}</span></div>
          <div class="kv"><span>优先级</span><span>{{ selected.priority }}</span></div>
          <div class="kv"><span>处理人</span><span>{{ selected.handler }}</span></div>
          <div class="kv"><span>关联来源</span><span class="mono">{{ selected.source }}</span></div>
          <el-alert type="info" :closable="false" show-icon class="mt-16" style="font-size:11.5px" :title="selected.desc" />

          <div class="section-title mt-24"><Clock3 :size="15" /> 状态流转</div>
          <div class="steps">
            <div v-for="(s, i) in ['待处理','处理中','待审核','已完成']" :key="s" class="step" :class="{ done: ['待处理','处理中','待审核','已完成'].indexOf(selected.status) >= i, current: selected.status === s }">
              <span class="step-dot"><CheckCircle2 v-if="['待处理','处理中','待审核','已完成'].indexOf(selected.status) > i" :size="12" /></span>
              <span>{{ s }}</span>
            </div>
          </div>
          <el-alert v-if="selected.status === '已驳回'" type="error" :closable="false" show-icon class="mt-12" style="font-size:11.5px" title="该工单已被驳回，可由提交人通过「重新提交」回到待处理。" />

          <div class="section-title mt-24"><ShieldCheck :size="15" /> 处置操作（action）</div>
          <div class="transition-list">
            <el-button v-for="t in actions" :key="t.action" :type="t.to === '已驳回' ? 'danger' : 'primary'" :plain="t.to === '已驳回'" @click="doAction(t)">{{ t.label }} → {{ t.to }}</el-button>
            <span v-if="!actions.length" class="tiny muted">{{ selected.systemClosed ? '业务留痕工单由系统关闭，不支持人工流转' : '当前角色 / 状态下无可用 action' }}</span>
          </div>
          <el-button size="small" class="mt-12" @click="testIllegal"><Ban :size="12" style="margin-right:3px" /> 验证非法流转（400）</el-button>

          <div v-if="selected.subType === '可疑交易上报'" class="mt-24">
            <div class="section-title"><Send :size="15" /> 可疑交易上报</div>
            <el-alert type="warning" :closable="false" show-icon style="font-size:11.5px" title="待核查线索不等于可疑结论；模拟报送在风控页线索「已确认」后执行，本页不提供报送入口。" />
          </div>

          <label class="field mt-24"><span>处置备注（随每次流转写入 flow_log）</span><el-input v-model="note" type="textarea" :rows="3" placeholder="记录核查依据与结论…" /></label>

          <div class="section-title mt-24"><Clock3 :size="15" /> 流转日志 flow_log（{{ selected.flow_log?.length || 0 }}）</div>
          <div v-for="(log, i) in selected.flow_log || []" :key="i" class="card card-pad mb-12" style="padding:12px 14px">
            <div class="row between"><b class="small">{{ log.action }}</b><span class="tiny muted">{{ log.time }}</span></div>
            <div class="tiny muted mt-8">{{ log.from || '创建' }} → {{ log.to }} · {{ log.user }}（{{ log.role || 'system' }}）</div>
            <div v-if="log.note" class="tiny mt-8">{{ log.note }}</div>
          </div>
          <div v-if="!selected.flow_log?.length" class="tiny muted">暂无流转日志</div>
        </div>
      </template>
    </el-drawer>

    <el-drawer v-model="createOpen" :with-header="false" size="min(520px, 100%)">
      <div class="drawer-head">
        <div>
          <h2 style="font-size:17px;margin:0;color:var(--navy-900)">手工创建工单</h2>
          <div class="tiny muted mt-8">仅开放「投诉建议」「风评重做」，其余类型返回 400</div>
        </div>
        <el-button circle size="small" aria-label="关闭创建工单" @click="createOpen = false"><X :size="14" /></el-button>
      </div>
      <div class="drawer-body">
        <label class="field mb-16">
          <span>工单类型</span>
          <el-select v-model="form.type" style="width:100%">
            <el-option v-for="t in MANUAL_ORDER_TYPES" :key="t" :value="t" :label="t" />
          </el-select>
        </label>
        <label class="field mb-16">
          <span>客户</span>
          <el-select v-model="form.customerId" placeholder="请选择名下客户" clearable style="width:100%">
            <el-option v-for="c in store.visibleCustomers" :key="c.id" :value="c.id" :label="`${c.name}（${c.id}）`" />
          </el-select>
        </label>
        <label class="field mb-16">
          <span>优先级</span>
          <el-select v-model="form.priority" style="width:100%">
            <el-option value="普通" label="普通" /><el-option value="紧急" label="紧急" /><el-option value="特急" label="特急" />
          </el-select>
        </label>
        <label class="field mb-16">
          <span>业务内容</span>
          <el-input v-model="form.content" type="textarea" :rows="4" placeholder="填写投诉内容或风评重做说明…" />
        </label>
        <el-alert v-if="formError" type="error" :closable="false" show-icon style="font-size:11.5px" :title="formError" />
        <div class="row wrap mt-16" style="gap:8px">
          <el-button type="primary" @click="createOrder">创建工单</el-button>
          <el-button size="small" @click="demoIllegalType">验证非法类型（400）</el-button>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.status-grid { grid-template-columns: repeat(5, minmax(0, 1fr)); }
.status-card { padding: 16px 18px; cursor: pointer; transition: all .16s; }
.status-card:hover, .status-card.active { border-color: var(--gold-500); background: #fffcf3; }
.status-label { font-size: 11.5px; color: var(--muted); }
.status-count { font-size: 23px; font-weight: 700; color: var(--navy-900); margin-top: 4px; }
.mono { font-family: Consolas, monospace; font-size: 11.5px; }
.section-title { display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 700; color: var(--navy-800); margin-bottom: 12px; }
.steps { display: flex; gap: 0; align-items: center; }
.step { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 7px; font-size: 10.5px; color: var(--muted); position: relative; }
.step::before { content: ''; position: absolute; top: 9px; left: -50%; width: 100%; height: 2px; background: var(--border); z-index: 0; }
.step:first-child::before { display: none; }
.step.done::before { background: var(--green); }
.step-dot { width: 20px; height: 20px; border-radius: 50%; background: #fff; border: 2px solid var(--border); display: grid; place-items: center; color: #fff; position: relative; z-index: 1; }
.step.done .step-dot { background: var(--green); border-color: var(--green); }
.step.current .step-dot { box-shadow: 0 0 0 4px var(--green-soft); }
.step.done { color: var(--green); font-weight: 600; }
.transition-list { display: flex; gap: 8px; flex-wrap: wrap; }
.transition-list .el-button + .el-button { margin-left: 0; }
.field { display: grid; gap: 7px; }
.field > span { font-size: 12px; font-weight: 600; color: var(--text-secondary); }
/* Element Plus 微调：可点击表格行的指针样式 */
:deep(.clickable-row) { cursor: pointer; }
@media (max-width: 1180px) { .status-grid { grid-template-columns: repeat(2, 1fr); } }
</style>
