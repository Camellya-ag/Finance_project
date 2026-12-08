<script setup>
import { ref, computed, onMounted } from 'vue'
import { ClipboardList, ChevronDown, ChevronRight, RefreshCw, ArrowRight, Clock3 } from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store'
import {
  WO_TODO_STATUSES, WO_TRACE_TYPES, WO_FLOW_ACTION_LABELS,
  visibleWoActions, isWoTodo, validateWoAction, buildWoActionPayload,
  woStatusTone, woPriorityTone, fmtWoTime, fmtWoUser, woBizRows, woSummary,
} from '../data/workorderFlow.js'

// Dashboard 个人待办（2026-12-08）：列出"当前用户有至少一个可用操作"的工单，
// 操作能力与工单中心一致（共用 data/workorderFlow.js 的规则），全部在面板内完成。
// 待办判定与工单中心按钮逻辑同源：无权限/无操作的状态天然不出现，无需按角色特判。

const orders = ref([])
const loading = ref(false)
const forbidden = ref(false) // 403：无 workorder.view 权限（兜底，正常只可能是内部员工）
const error = ref('')
const expandedId = ref(null)

const acting = ref(false)
const dialogOpen = ref(false)
const dialogRule = ref(null)
const dialogOrder = ref(null)
const note = ref('')
const handlerInput = ref('')

const myId = computed(() => Number(store.user?.id) || 0)
const me = computed(() => ({ role: store.role, userId: myId.value }))

// 内部员工（经营分析）没有 workorder.view（OQ-38 只能查聚合统计），直接出说明空态，不调接口。
// 客户有 workorder.view：与员工同一套拉取，待办判定天然只命中"已驳回且本人可重提"的工单
// （OQ-54：提交人本人、或客户本人对其名下 customer_id 工单——员工代录的驳回单客户可重提）。
const noPermission = computed(() => store.role === 'analyst')

const todos = computed(() => orders.value.filter((o) => isWoTodo(o, me.value)))
const canOpenCenter = computed(() => store.can('workorders'))

async function load() {
  if (noPermission.value) return
  loading.value = true
  forbidden.value = false
  error.value = ''
  // 列表接口只支持单状态精确过滤；待办关心 4 个状态，并行各拉一页再合并去重。
  // 活跃工单量小，page_size 50 足够覆盖演示数据；排序后端按创建时间倒序，活跃单天然靠前。
  const results = await Promise.all(
    WO_TODO_STATUSES.map((s) => api.workOrders({ page: 1, page_size: 50, status: s })),
  )
  loading.value = false
  if (results.every((r) => r.code === 403)) { forbidden.value = true; orders.value = []; return }
  const firstError = results.find((r) => r.code !== 200)
  const merged = new Map()
  for (const res of results) {
    if (res.code !== 200) continue
    for (const o of res.data?.items || []) merged.set(o.id, o)
  }
  orders.value = [...merged.values()].sort((a, b) => String(b.create_time).localeCompare(String(a.create_time)))
  if (firstError) {
    error.value = `【${firstError.code}】${firstError.message || '部分状态加载失败'}${firstError.trace_id ? ` · trace_id: ${firstError.trace_id}` : ''}`
  }
}
onMounted(load)

function toggle(id) {
  expandedId.value = expandedId.value === id ? null : id
}

const actionsOf = (order) => visibleWoActions(order, me.value)

// 所有操作统一走弹窗：需要输入的（分派/补充材料/驳回）必填校验，
// 其余附可选备注（写进 flow_log），保持与工单中心一致的交互口径。
function openAction(order, rule) {
  dialogOrder.value = order
  dialogRule.value = rule
  note.value = ''
  handlerInput.value = ''
  dialogOpen.value = true
}

async function submitAction() {
  if (acting.value || !dialogOrder.value || !dialogRule.value) return
  const rule = dialogRule.value
  const invalid = validateWoAction(rule, { handlerInput: handlerInput.value, note: note.value })
  if (invalid) { store.notify(invalid, 'error'); return }
  acting.value = true
  const res = await api.workOrderUpdate(
    dialogOrder.value.id,
    buildWoActionPayload(rule, { handlerInput: handlerInput.value, note: note.value }),
  )
  acting.value = false
  if (res.code !== 200) {
    store.notify(`【${res.code || 500}】${res.message || '操作失败'}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`, 'error')
    return
  }
  dialogOpen.value = false
  store.notify(`${res.data.work_order_no}：${rule.label}成功，状态 → ${res.data.status}`)
  await load()
}

const fmtUser = (id) => fmtWoUser(id, myId.value, store.user?.name)

function rowTitle(order) {
  return `${order.order_type}${order.sub_type ? ` · ${order.sub_type}` : ''}`
}
const isTrace = (order) => WO_TRACE_TYPES.has(order.order_type)
</script>

<template>
  <el-card class="todo-panel mb-16">
    <template #header>
      <div class="between wrap" style="gap:8px">
        <h2 class="row small strong" style="margin:0">
          <ClipboardList :size="15" /> 个人待办
          <el-tag v-if="todos.length" size="small" type="danger" effect="plain">{{ todos.length }}</el-tag>
        </h2>
        <div class="row" style="gap:6px">
          <el-button text size="small" :loading="loading" :disabled="noPermission" aria-label="刷新待办" @click="load">
            <RefreshCw :size="13" style="margin-right:3px" />刷新
          </el-button>
          <el-button v-if="canOpenCenter" text size="small" type="primary" @click="$router.push('/workorders')">
            前往工单中心<ArrowRight :size="13" style="margin-left:2px" />
          </el-button>
        </div>
      </div>
    </template>

    <el-alert v-if="error" class="mb-16" type="warning" :title="error" :closable="false" show-icon />

    <!-- 无权限角色：内部员工没有 workorder.view，后端 403 -->
    <el-empty
      v-if="noPermission || forbidden"
      :image-size="56"
      description="当前角色无工单权限"
    />
    <el-empty v-else-if="!loading && !todos.length" :image-size="56" description="暂无待办工单，所有工单都已处理完毕" />

    <div v-else v-loading="loading" class="todo-list">
      <div v-for="order in todos" :key="order.id" class="todo-item glass">
        <button type="button" class="todo-head" :aria-expanded="expandedId === order.id" @click="toggle(order.id)">
          <ChevronDown v-if="expandedId === order.id" :size="14" class="muted" />
          <ChevronRight v-else :size="14" class="muted" />
          <span class="todo-title small strong">{{ rowTitle(order) }}</span>
          <el-tag size="small" :type="woStatusTone(order.status)">{{ order.status }}</el-tag>
          <el-tag size="small" :type="woPriorityTone(order.priority)" effect="plain">{{ order.priority }}</el-tag>
          <span class="tiny muted mono">{{ order.work_order_no }}</span>
          <span class="tiny muted todo-time">{{ fmtWoTime(order.create_time) }}</span>
        </button>
        <div class="todo-meta tiny muted">
          <span v-if="order.customer_name">客户：{{ order.customer_name }}</span>
          <span v-if="woSummary(order.biz_content)" class="todo-summary">{{ woSummary(order.biz_content) }}</span>
        </div>

        <div v-if="expandedId === order.id" class="todo-detail">
          <el-descriptions :column="2" border size="small">
            <el-descriptions-item><template #label>客户</template>{{ order.customer_name || '—' }}（#{{ order.customer_id }}）</el-descriptions-item>
            <el-descriptions-item><template #label>提交人</template>{{ fmtUser(order.submitter_id) }}</el-descriptions-item>
            <el-descriptions-item><template #label>当前处理人</template>{{ fmtUser(order.handler_id) }}</el-descriptions-item>
            <el-descriptions-item><template #label>更新时间</template>{{ fmtWoTime(order.update_time) }}</el-descriptions-item>
            <el-descriptions-item v-if="order.alert_id"><template #label>关联预警</template>#{{ order.alert_id }}</el-descriptions-item>
            <el-descriptions-item v-if="order.transaction_id"><template #label>关联交易</template>#{{ order.transaction_id }}</el-descriptions-item>
          </el-descriptions>

          <template v-if="woBizRows(order.biz_content).length">
            <div class="tiny strong mt-12 mb-8" style="color:var(--navy-800)">业务内容</div>
            <el-descriptions :column="1" border size="small">
              <el-descriptions-item v-for="(row, i) in woBizRows(order.biz_content)" :key="i">
                <template #label>{{ row[0] }}</template><span style="white-space:pre-wrap">{{ row[1] }}</span>
              </el-descriptions-item>
            </el-descriptions>
          </template>

          <template v-if="order.flow_log?.length">
            <div class="tiny strong mt-12 mb-8" style="color:var(--navy-800)"><Clock3 :size="12" style="vertical-align:-1px" /> 流转日志</div>
            <div v-for="(log, i) in order.flow_log.slice(-3)" :key="i" class="tiny muted flow-line">
              {{ fmtWoTime(log.at) }} · {{ WO_FLOW_ACTION_LABELS[log.action] || log.action }}（{{ log.from || '创建' }} → {{ log.to }}）· {{ fmtUser(log.by) }}
              <span v-if="log.note"> · {{ log.note }}</span>
            </div>
          </template>

          <div class="row mt-12" style="gap:8px;flex-wrap:wrap">
            <el-button
              v-for="a in actionsOf(order)"
              :key="a.action"
              size="small"
              :type="a.danger ? 'danger' : 'primary'"
              :plain="a.danger"
              @click="openAction(order, a)"
            >{{ a.label }}</el-button>
            <span v-if="isTrace(order)" class="tiny muted">业务留痕工单由系统自动关闭，不支持人工流转</span>
          </div>
        </div>
      </div>
    </div>

    <el-dialog
      v-model="dialogOpen"
      :title="dialogRule ? `${dialogRule.label} · ${dialogOrder?.work_order_no || ''}` : ''"
      width="min(440px, 94vw)"
    >
      <el-form v-if="dialogRule" label-position="top" @submit.prevent="submitAction">
        <el-form-item v-if="dialogRule.needHandler" label="处理人员工 ID" required>
          <el-input v-model="handlerInput" placeholder="处理人员工 ID" />
          <div class="tiny muted" style="margin-top:4px">后端暂无员工列表接口，需手填员工 ID</div>
        </el-form-item>
        <el-form-item :label="dialogRule.needNote ? '处置备注（必填，随本次流转写入 flow_log）' : '处置备注（可选，随本次流转写入 flow_log）'" :required="dialogRule.needNote">
          <el-input v-model="note" type="textarea" :rows="3" maxlength="500" placeholder="记录核查依据与结论…" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="acting" @click="dialogOpen = false">取消</el-button>
        <el-button :type="dialogRule?.danger ? 'danger' : 'primary'" :loading="acting" @click="submitAction">
          {{ acting ? '提交中…' : `确认${dialogRule?.label || ''}` }}
        </el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<style scoped>
.todo-list { display: flex; flex-direction: column; gap: 10px; }
.todo-item { border-radius: var(--radius); padding: 10px 12px; }
.todo-head {
  display: flex; align-items: center; gap: 8px; width: 100%;
  background: none; border: none; padding: 0; cursor: pointer; text-align: left;
  font-family: inherit; flex-wrap: wrap;
}
.todo-title { color: var(--navy-900); }
.todo-time { margin-left: auto; }
.todo-meta { display: flex; gap: 12px; margin-top: 4px; padding-left: 22px; flex-wrap: wrap; }
.todo-summary { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 60%; }
.todo-detail { margin-top: 10px; padding-left: 22px; }
.flow-line { line-height: 1.7; }
.mono { font-family: Consolas, monospace; }
.mb-8 { margin-bottom: 8px; }
</style>
