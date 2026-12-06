<script setup>
import { ref, computed, onMounted } from 'vue'
import { ClipboardList, Plus, Clock3, ShieldCheck, X, FileText } from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store'

// 工单中心（API 2.9 / FR-606）：列表范围与流转权限全部由后端判定，
// 页面只按"当前状态 + 我是不是管理员/处理人/提交人"决定显示哪些按钮，后端 403/400 时如实提示。
const STATUSES = ['待处理', '处理中', '待审核', '已完成', '已驳回']
const ORDER_TYPES = ['投诉建议', '风评重做', '产品申购', '产品赎回', '资金转账', '信息变更', '可疑交易上报']
const BUSINESS_TRACE_TYPES = new Set(['产品申购', '产品赎回', '资金转账', '信息变更'])
const PRIORITIES = ['普通', '紧急', '特急']

// 7 条合法迁移（API 2.9 的表）。who：admin=仅管理员，handler=仅当前处理人，submitter=仅提交人。
const ACTIONS = [
  { action: 'assign', label: '分派', who: 'admin', status: '待处理', needHandler: true },
  { action: 'submit', label: '提交审核', who: 'handler', status: '处理中' },
  { action: 'request_info', label: '补充材料', who: 'handler', status: '处理中', needNote: true },
  { action: 'approve', label: '审核通过', who: 'admin', status: '待审核' },
  { action: 'reject', label: '驳回', who: 'admin', status: '待审核', danger: true, needNote: true },
  { action: 'send_back', label: '退回处理', who: 'admin', status: '待审核' },
  { action: 'resubmit', label: '重新提交', who: 'submitter', status: '已驳回' },
]

const orders = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const error = ref('')
const statusFilter = ref('')
const typeFilter = ref('')

const selected = ref(null)
const note = ref('')
const handlerInput = ref('')
const acting = ref(false)

const createOpen = ref(false)
const creating = ref(false)
const createError = ref('')
const form = ref({ customerId: '', priority: '普通', description: '' })

function fail(res, prefix = '') {
  const text = `【${res.code || 500}】${prefix}${res.message || '请求失败'}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`
  store.notify(text, 'error')
  return text
}

let listRequest = 0
async function load() {
  const current = ++listRequest
  loading.value = true
  error.value = ''
  const res = await api.workOrders({
    page: page.value, page_size: pageSize,
    status: statusFilter.value || undefined,
    order_type: typeFilter.value || undefined,
  })
  if (current !== listRequest) return
  loading.value = false
  if (res.code !== 200) { orders.value = []; total.value = 0; error.value = fail(res); return }
  orders.value = res.data?.items || []
  total.value = res.data?.total || 0
  // 详情打开时同步最新数据（流转后刷新时间线）
  if (selected.value) {
    const fresh = orders.value.find((o) => o.id === selected.value.id)
    if (fresh) selected.value = fresh
  }
}
function filter() { page.value = 1; load() }
onMounted(load)

const myId = computed(() => Number(store.user?.id) || 0)
const isTrace = computed(() => selected.value && BUSINESS_TRACE_TYPES.has(selected.value.order_type))

// 按钮是否显示只看当前状态和"我是不是管理员 / 当前处理人 / 提交人"；权限最终由后端判定。
function visibleActions(order) {
  if (!order || BUSINESS_TRACE_TYPES.has(order.order_type)) return []
  return ACTIONS.filter((a) => {
    if (a.status !== order.status) return false
    if (a.who === 'admin') return store.role === 'admin'
    if (a.who === 'handler') return order.handler_id === myId.value
    if (a.who === 'submitter') return order.submitter_id === myId.value
    return false
  })
}

async function doAction(rule) {
  if (!selected.value || acting.value) return
  let handlerId
  if (rule.needHandler) {
    const n = Number(handlerInput.value)
    if (!Number.isInteger(n) || n < 1) { store.notify('分派必须先填写处理人员工 ID', 'error'); return }
    handlerId = n
  }
  if (rule.needNote && !note.value.trim()) { store.notify(`执行「${rule.label}」需要填写处置备注`, 'error'); return }
  acting.value = true
  error.value = ''
  const res = await api.workOrderUpdate(selected.value.id, {
    action: rule.action,
    ...(handlerId ? { handler_id: handlerId } : {}),
    ...(note.value.trim() ? { note: note.value.trim() } : {}),
  })
  acting.value = false
  if (res.code !== 200) { error.value = fail(res); return }
  note.value = ''
  handlerInput.value = ''
  store.notify(`${res.data.work_order_no}：${rule.label}成功，状态 → ${res.data.status}`)
  await load()
}

// 手工创建：客户经理建"投诉建议"、理财顾问建"风评重做"（API 2.9），其余类型由系统生成。
const createType = computed(() => store.role === 'manager' ? '投诉建议' : store.role === 'advisor' ? '风评重做' : '')
function openCreate() {
  form.value = { customerId: '', priority: '普通', description: '' }
  createError.value = ''
  createOpen.value = true
}
async function createOrder() {
  if (creating.value) return
  const customerId = Number(form.value.customerId)
  if (!Number.isInteger(customerId) || customerId < 1) { createError.value = '请填写客户编号（sys_user 自增 ID）'; return }
  if (!form.value.description.trim()) { createError.value = '请填写业务内容'; return }
  creating.value = true
  createError.value = ''
  const res = await api.workorderCreate({
    order_type: createType.value,
    customer_id: customerId,
    priority: form.value.priority,
    biz_content: { description: form.value.description.trim(), source: '工单中心手工创建' },
  })
  creating.value = false
  if (res.code !== 200) { createError.value = `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`; return }
  createOpen.value = false
  store.notify(`${res.data.work_order_no} 已创建（${createType.value}）`)
  page.value = 1
  await load()
}

function fmtTime(t) {
  return t ? String(t).slice(0, 19).replace('T', ' ') : '—'
}
function fmtUser(id) {
  if (id == null) return '—'
  return id === myId.value ? `${store.user?.name || '我'}（#${id}）` : `员工 #${id}`
}
function bizRows(content) {
  if (!content || typeof content !== 'object') return []
  return Object.entries(content).map(([k, v]) => [k, typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v)])
}
const FLOW_ACTION_LABELS = {
  create: '创建', assign: '分派', submit: '提交审核', request_info: '补充材料',
  approve: '审核通过', reject: '驳回', send_back: '退回处理', resubmit: '重新提交',
}
const priorityTone = (p) => p === '特急' ? 'danger' : p === '紧急' ? 'warning' : 'info'
const statusTone = (s) => s === '已完成' ? 'success' : s === '已驳回' ? 'danger' : s === '待审核' ? 'info' : s === '处理中' ? 'primary' : 'warning'
const stepActive = computed(() => {
  if (!selected.value) return 0
  if (selected.value.status === '已完成') return 4
  if (selected.value.status === '已驳回') return 2
  return ['待处理', '处理中', '待审核'].indexOf(selected.value.status)
})
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">工单中心</span></template>
      <template #extra>
        <el-tag size="small" type="info" effect="plain" style="margin-right:8px">共 {{ total }} 张</el-tag>
        <el-button v-if="createType" type="primary" size="small" @click="openCreate"><Plus :size="14" style="margin-right:3px" />新建{{ createType }}</el-button>
      </template>
    </el-page-header>
    <div class="mb-16"><el-text type="info" size="small">列表范围按角色由服务端划定 · 7 条合法迁移 · 业务留痕工单只读</el-text></div>
    <el-alert v-if="error" class="mb-16" type="error" :title="error" :closable="false" show-icon />

    <el-card :body-style="{ padding: '0' }">
      <template #header>
        <div class="between wrap" style="gap:8px">
          <h2 class="row small strong" style="margin:0"><ClipboardList :size="15" /> 工单列表</h2>
          <div class="row" style="gap:8px">
            <el-select v-model="statusFilter" placeholder="全部状态" aria-label="工单状态" clearable style="width:120px" @change="filter">
              <el-option v-for="s in STATUSES" :key="s" :value="s" :label="s" />
            </el-select>
            <el-select v-model="typeFilter" placeholder="全部类型" aria-label="工单类型" clearable style="width:130px" @change="filter">
              <el-option v-for="t in ORDER_TYPES" :key="t" :value="t" :label="t" />
            </el-select>
          </div>
        </div>
      </template>
      <el-table v-loading="loading" :data="orders" style="width:100%" row-class-name="clickable-row" @row-click="(row) => { selected = row; note = ''; handlerInput = '' }">
        <el-table-column label="工单号" width="180">
          <template #default="{ row }"><span class="mono tiny">{{ row.work_order_no }}</span></template>
        </el-table-column>
        <el-table-column label="类型" width="110">
          <template #default="{ row }"><span class="small">{{ row.order_type }}</span><div v-if="row.sub_type" class="tiny muted">{{ row.sub_type }}</div></template>
        </el-table-column>
        <el-table-column label="客户" width="130">
          <template #default="{ row }">
            <span class="small">{{ row.customer_name || '—' }}</span>
            <div class="tiny muted mono">{{ row.customer_phone || '' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="优先级" width="80" align="center">
          <template #default="{ row }"><el-tag size="small" :type="priorityTone(row.priority)">{{ row.priority }}</el-tag></template>
        </el-table-column>
        <el-table-column label="状态" width="90" align="center">
          <template #default="{ row }"><el-tag size="small" :type="statusTone(row.status)">{{ row.status }}</el-tag></template>
        </el-table-column>
        <el-table-column label="当前节点" width="90" align="center">
          <template #default="{ row }"><span class="small">{{ row.current_node || '—' }}</span></template>
        </el-table-column>
        <el-table-column label="处理人" width="110">
          <template #default="{ row }"><span class="small">{{ fmtUser(row.handler_id) }}</span></template>
        </el-table-column>
        <el-table-column label="创建时间" width="160">
          <template #default="{ row }"><span class="tiny">{{ fmtTime(row.create_time) }}</span></template>
        </el-table-column>
        <template #empty><el-empty :description="loading ? '正在加载…' : '没有符合条件的工单'" :image-size="64" /></template>
      </el-table>
      <div class="row between" style="padding:12px 16px">
        <span class="small muted">共 {{ total }} 张</span>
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

    <el-drawer :model-value="Boolean(selected)" :with-header="false" size="min(560px, 100%)" @update:model-value="(v) => { if (!v) selected = null }">
      <template v-if="selected">
        <div class="drawer-head">
          <div>
            <div class="row" style="gap:8px"><b class="mono" style="font-size:14px;color:var(--navy-900)">{{ selected.work_order_no }}</b><el-tag size="small" :type="statusTone(selected.status)">{{ selected.status }}</el-tag></div>
            <div class="tiny muted mt-8">{{ selected.order_type }}{{ selected.sub_type ? ` · ${selected.sub_type}` : '' }} · 创建于 {{ fmtTime(selected.create_time) }}</div>
          </div>
          <el-button circle size="small" aria-label="关闭工单详情" @click="selected = null"><X :size="14" /></el-button>
        </div>
        <div class="drawer-body">
          <el-descriptions :column="1" border size="small">
            <el-descriptions-item><template #label>客户</template>{{ selected.customer_name || '—' }}（#{{ selected.customer_id }}）{{ selected.customer_phone ? ` · ${selected.customer_phone}` : '' }}</el-descriptions-item>
            <el-descriptions-item><template #label>优先级</template>{{ selected.priority }}</el-descriptions-item>
            <el-descriptions-item><template #label>提交人</template>{{ fmtUser(selected.submitter_id) }}</el-descriptions-item>
            <el-descriptions-item><template #label>当前处理人</template>{{ fmtUser(selected.handler_id) }}</el-descriptions-item>
            <el-descriptions-item v-if="selected.reviewer_id"><template #label>审核人</template>{{ fmtUser(selected.reviewer_id) }}</el-descriptions-item>
            <el-descriptions-item v-if="selected.alert_id"><template #label>关联预警</template>#{{ selected.alert_id }}</el-descriptions-item>
            <el-descriptions-item v-if="selected.transaction_id"><template #label>关联交易</template>#{{ selected.transaction_id }}</el-descriptions-item>
            <el-descriptions-item><template #label>更新时间</template>{{ fmtTime(selected.update_time) }}</el-descriptions-item>
          </el-descriptions>

          <div class="section-title mt-24"><FileText :size="15" /> 业务内容</div>
          <el-descriptions v-if="bizRows(selected.biz_content).length" :column="1" border size="small">
            <el-descriptions-item v-for="(row, i) in bizRows(selected.biz_content)" :key="i"><template #label>{{ row[0] }}</template><span style="white-space:pre-wrap">{{ row[1] }}</span></el-descriptions-item>
          </el-descriptions>
          <div v-else class="tiny muted">无业务内容</div>

          <div class="section-title mt-24"><Clock3 :size="15" /> 状态流转</div>
          <el-steps :active="stepActive" finish-status="success" align-center>
            <el-step v-for="s in ['待处理', '处理中', '待审核', '已完成']" :key="s" :title="s" />
          </el-steps>
          <el-alert v-if="selected.status === '已驳回'" type="error" :closable="false" show-icon class="mt-12" style="font-size:11.5px" title="该工单已被驳回，可由提交人通过「重新提交」回到待处理。" />

          <div class="section-title mt-24"><ShieldCheck :size="15" /> 处置操作</div>
          <template v-if="isTrace">
            <el-alert type="info" :closable="false" show-icon style="font-size:11.5px" title="业务留痕工单由系统在业务完成时自动关闭，不支持人工流转。" />
          </template>
          <template v-else>
            <div v-if="selected.status === '待处理' && store.role === 'admin'" class="row" style="gap:8px;margin-bottom:10px">
              <el-input v-model="handlerInput" placeholder="处理人员工 ID" style="width:180px" size="small" />
              <span class="tiny muted">后端暂无员工列表接口，需手填员工 ID</span>
            </div>
            <div class="transition-list">
              <el-button
                v-for="a in visibleActions(selected)"
                :key="a.action"
                :type="a.danger ? 'danger' : 'primary'"
                :plain="a.danger"
                :loading="acting"
                @click="doAction(a)"
              >{{ a.label }}</el-button>
              <span v-if="!visibleActions(selected).length" class="tiny muted">当前角色 / 状态下无可用操作（已完成、他人处理中或权限不足）</span>
            </div>
            <el-form label-position="top" class="mt-16" @submit.prevent>
              <el-form-item label="处置备注（随本次流转写入 flow_log）">
                <el-input v-model="note" type="textarea" :rows="2" maxlength="500" placeholder="记录核查依据与结论…" />
              </el-form-item>
            </el-form>
          </template>

          <div class="section-title mt-24"><Clock3 :size="15" /> 流转日志 flow_log（{{ selected.flow_log?.length || 0 }}）</div>
          <el-timeline v-if="selected.flow_log?.length">
            <el-timeline-item
              v-for="(log, i) in selected.flow_log"
              :key="i"
              :timestamp="fmtTime(log.at)"
              :type="log.action === 'approve' ? 'success' : log.action === 'reject' ? 'danger' : 'primary'"
              placement="top"
            >
              <div class="small strong">{{ FLOW_ACTION_LABELS[log.action] || log.action }}<span class="muted tiny"> · {{ log.from || '创建' }} → {{ log.to }}</span></div>
              <div class="tiny muted mt-8" style="margin-top:2px">操作人：{{ fmtUser(log.by) }}</div>
              <div v-if="log.note" class="tiny mt-8" style="margin-top:2px;white-space:pre-wrap">{{ log.note }}</div>
            </el-timeline-item>
          </el-timeline>
          <div v-else class="tiny muted">暂无流转日志</div>
        </div>
      </template>
    </el-drawer>

    <el-dialog v-model="createOpen" :title="`新建${createType}工单`" width="min(480px, 94vw)">
      <el-form label-position="top" @submit.prevent="createOrder">
        <el-form-item label="工单类型">
          <el-input :model-value="createType" disabled />
          <div class="tiny muted" style="margin-top:4px">手工只能创建「投诉建议」（客户经理）和「风评重做」（理财顾问），其余类型由系统生成（API 2.9）</div>
        </el-form-item>
        <el-form-item label="客户编号" required>
          <el-input v-model="form.customerId" placeholder="名下客户的 sys_user 编号" />
        </el-form-item>
        <el-form-item label="优先级">
          <el-select v-model="form.priority" style="width:100%">
            <el-option v-for="p in PRIORITIES" :key="p" :value="p" :label="p" />
          </el-select>
        </el-form-item>
        <el-form-item label="业务内容" required>
          <el-input v-model="form.description" type="textarea" :rows="4" maxlength="2000" placeholder="填写投诉内容或风评重做说明…" />
        </el-form-item>
        <el-alert v-if="createError" type="error" :title="createError" :closable="false" show-icon />
      </el-form>
      <template #footer>
        <el-button :disabled="creating" @click="createOpen = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="createOrder">{{ creating ? '创建中…' : '创建工单' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.mono { font-family: Consolas, monospace; font-size: 11.5px; }
.section-title { display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 700; color: var(--navy-800); margin-bottom: 12px; }
.transition-list { display: flex; gap: 8px; flex-wrap: wrap; }
.transition-list .el-button + .el-button { margin-left: 0; }
:deep(.clickable-row) { cursor: pointer; }
</style>
