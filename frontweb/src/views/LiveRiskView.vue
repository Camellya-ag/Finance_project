<script setup>
// 风控监测 Agent 真实模式页（API 2.8、2.12，FR-601/602/605，OQ-17/OQ-20）。
// 页面只做展示与调用：分级、状态机、对象级授权全部在后端；按钮显隐只按当前状态和角色。
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import {
  ShieldAlert, ShieldCheck, Radio, AlertTriangle, Clock3, CheckCircle2, XCircle, Send, Zap,
  UsersRound,
} from 'lucide-vue-next'
import { ElMessage, ElMessageBox } from 'element-plus'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import CustomerSelect from '../components/CustomerSelect.vue'
import api from '../api/index.js'
import { store } from '../store'
import { buildFaqGroups } from '../data/agentFaq'

const LEVEL_TAG = { red: 'danger', yellow: 'warning', blue: 'primary' }
const LEVEL_LABEL = { red: '红', yellow: '黄', blue: '蓝' }
const STATUS_TAG = { 未处理: 'danger', 处理中: 'warning', 已确认: 'success', 已排除: 'info' }
const ACTION_LABEL = { start: '开始处理', confirm: '确认', dismiss: '排除', report: '模拟报送' }

const route = useRoute()
const chatRef = ref(null)

// 意图清单是后端 risk.py `_PERMISSION_BY_INTENT` 的前端展示副本——后端新增意图时这里要同步。
// 管理员能进对话（chat.risk）但没有处置、报送权限，会在授权节点被拒。
const intents = [
  ['查预警', 'alert.view', '只读：列表筛选与编号详情'],
  ['处置预警', 'alert.handle', '开始处理 / 确认 / 排除，确认与排除必填结论'],
  ['可疑上报', 'alert.report', '把已确认线索模拟报送监管，需预警编号'],
]

// ---------- 预警列表 ----------
const alerts = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const loading = ref(false)
const filters = ref({ level: '', status: '', source: '', customer_id: '', date_range: null })

// 统一错误提示：400/403 等后端错误用 Element 提示一次（grouping 去重）。
function apiFailed(res) {
  if (!res || res.code === 200) return false
  ElMessage({
    message: `【${res.code || 500}】${res.message || '请求失败'} · trace_id: ${res.trace_id || '—'}`,
    type: 'error', duration: 4500, grouping: true,
  })
  return true
}

function listQuery() {
  const q = { page: page.value, page_size: pageSize.value }
  if (filters.value.level) q.level = filters.value.level
  if (filters.value.status) q.status = filters.value.status
  if (filters.value.source) q.source = filters.value.source
  const cid = String(filters.value.customer_id || '').trim()
  if (cid && /^\d+$/.test(cid)) q.customer_id = Number(cid)
  const range = filters.value.date_range
  if (Array.isArray(range) && range[0] && range[1]) {
    q.date_from = new Date(range[0]).toISOString()
    q.date_to = new Date(range[1]).toISOString()
  }
  return q
}

async function loadAlerts() {
  loading.value = true
  try {
    const res = await api.riskAlerts(listQuery())
    if (apiFailed(res)) return
    alerts.value = res.data?.items || []
    total.value = res.data?.total || 0
  } finally { loading.value = false }
}

function applyFilters() {
  page.value = 1
  loadAlerts()
}

function resetFilters() {
  filters.value = { level: '', status: '', source: '', customer_id: '', date_range: null }
  applyFilters()
}

function onPageChange(p) {
  page.value = p
  loadAlerts()
}

function fmtTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString('zh-CN', { hour12: false })
}

// ---------- 详情抽屉 ----------
const drawerOpen = ref(false)
const detailLoading = ref(false)
const detail = ref(null)
const acting = ref(false)

async function openAlert(id) {
  drawerOpen.value = true
  detailLoading.value = true
  detail.value = null
  try {
    const res = await api.riskAlert(id)
    if (apiFailed(res)) { drawerOpen.value = false; return }
    detail.value = res.data
  } finally { detailLoading.value = false }
}

function openRow(row) { openAlert(row.alert_id) }

// 详情里的命中规则：trigger_detail.hits 为规则命中来源；可疑意图来源只有 topic/count
const detailHits = computed(() => {
  const td = detail.value?.trigger_detail
  if (td && Array.isArray(td.hits)) return td.hits
  return []
})

const isRiskOfficer = computed(() => store.role === 'risk')
// 按钮显隐按当前状态与角色：状态机合法性由后端判定（非法返回 400 且状态不变）
const canStart = computed(() => isRiskOfficer.value && detail.value?.status === '未处理')
const canSettle = computed(() => isRiskOfficer.value && ['未处理', '处理中'].includes(detail.value?.status))
const canReport = computed(() => isRiskOfficer.value && detail.value?.status === '已确认' && detail.value?.report_status !== '模拟报送')

async function doHandle(action, handleResult) {
  if (!detail.value || acting.value) return
  acting.value = true
  const alertId = detail.value.alert_id
  try {
    const res = await api.riskHandle(alertId, { action, handle_result: handleResult || undefined })
    if (apiFailed(res)) return
    ElMessage({ message: `预警 ${res.data?.alert_no || ''} 已${ACTION_LABEL[action] || action}`, type: 'success', duration: 3000, grouping: true })
    // 处置后刷新详情与列表：状态、报送状态、关联工单都可能变化
    await openAlert(alertId)
    loadAlerts()
  } finally { acting.value = false }
}

function startHandle() { doHandle('start') }

// 确认 / 排除弹 el-dialog 要求填结论（必填，API 2.8）
function settle(action) {
  const label = ACTION_LABEL[action]
  ElMessageBox.prompt(`请填写${label}结论（必填，将作为处置结论留痕）`, `${label}待核查线索`, {
    // label 本身即动作名（确认/排除），直接用作按钮文案，避免"确认确认"叠字
    confirmButtonText: label,
    cancelButtonText: '取消',
    inputType: 'textarea',
    inputPlaceholder: '填写核查依据与处理结论…',
    inputValidator: (v) => (v && v.trim() ? true : `${label}必须填写结论`),
  }).then(({ value }) => {
    doHandle(action, value.trim())
  }).catch(() => {})
}

function report() {
  ElMessageBox.confirm('报送为模拟状态，未对接真实监管渠道（OQ-17）。确定生成「模拟报送」状态吗？', '模拟报送', {
    confirmButtonText: '模拟报送',
    cancelButtonText: '取消',
    type: 'warning',
  }).then(() => doHandle('report')).catch(() => {})
}

// ---------- 提交监测 ----------
// 提交对象不限定特定客户：权限与归属由服务端校验（risk.monitor + 对象级授权），
// 客户用 CustomerSelect 下拉选择，接口不可用时退回手输编号。
const monitorForm = ref({
  customer_id: '',
  transaction_type: '转账',
  direction: '转出',
  amount: '',
  timestamp: '',
  counterparty_account: '',
  counterparty_name: '',
  counterparty_region: '中国',
  fund_channel: '账户',
})
const monitoring = ref(false)
const monitorResult = ref(null)

const monitorRules = {
  customer_id: [{ required: true, pattern: /^\d+$/, message: '客户编号为数字 ID', trigger: 'blur' }],
  transaction_type: [{ required: true, message: '请选择交易类型', trigger: 'change' }],
  amount: [{ required: true, pattern: /^\d+(\.\d{1,2})?$/, message: '金额为不超过两位小数的数字', trigger: 'blur' }],
}
const monitorFormRef = ref(null)

async function submitMonitor() {
  if (monitoring.value) return
  const valid = await monitorFormRef.value?.validate().catch(() => false)
  if (!valid) return
  monitoring.value = true
  monitorResult.value = null
  try {
    const f = monitorForm.value
    const body = {
      customer_id: Number(f.customer_id),
      transaction_type: f.transaction_type,
      direction: f.direction || undefined,
      amount: f.amount,
      // datetime-local 值为 "YYYY-MM-DDTHH:mm" 不带时区，按后端口径补北京时间
      timestamp: f.timestamp ? `${f.timestamp}+08:00` : undefined,
      counterparty_account: f.counterparty_account || undefined,
      counterparty_name: f.counterparty_name || undefined,
      counterparty_region: f.counterparty_region || undefined,
      fund_channel: f.fund_channel || undefined,
    }
    const res = await api.riskMonitor(body)
    if (apiFailed(res)) return
    monitorResult.value = res.data
    if (res.data?.alert) {
      ElMessage({ message: `命中规则，已生成待核查线索 ${res.data.alert.alert_no}`, type: 'warning', duration: 4500, grouping: true })
      loadAlerts()
    } else {
      ElMessage({ message: '监测完成：未命中任何规则', type: 'success', duration: 3000, grouping: true })
    }
  } finally { monitoring.value = false }
}

// ---------- 通知跳转：/risk?alert=<id> 打开对应预警 ----------
watch(() => route.query.alert, (id) => {
  const n = Number(id)
  if (Number.isInteger(n) && n >= 1) openAlert(n)
}, { immediate: true })

// ---------- 对话（SSE 错误只提示一次） ----------
let lastErrorKey = ''
function onStreamError(err) {
  const key = `${err.code}:${err.message}:${err.trace_id}`
  if (key === lastErrorKey) return
  lastErrorKey = key
  setTimeout(() => { lastErrorKey = '' }, 3000)
  store.notify(`【${err.code}】${err.message}${err.trace_id ? ` · trace_id: ${err.trace_id}` : ''}`, 'error')
}

// OQ-42：欢迎语在空会话时与示例问题一起展示（不再作为预置消息）
const welcome = '您好，我是风控监测 Agent。可以查询待核查线索、按编号处置（开始处理 / 确认 / 排除）或对已确认线索模拟报送。回复正文里的编号可能被掩码遮盖，请以结构化表格为准。'
// 常见问题按角色动态生成（src/data/agentFaq.js）：风控专员才有处置/报送示例，
// 管理员只有查询（处置、报送对他出现在越权测试组，预期被授权节点拒绝）。
const questionGroups = computed(() => buildFaqGroups('risk', store.role))
const suggestions = computed(() => questionGroups.value
  .filter((g) => g.tone !== 'danger')
  .flatMap((g) => g.questions)
  .slice(0, 5))

onMounted(loadAlerts)
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">风控监测 Agent</span></template>
      <template #extra>
        <el-tag size="small" type="success" effect="light"><ShieldCheck :size="12" style="vertical-align:-2px;margin-right:3px" />待核查线索 · 一步处置</el-tag>
        <el-tag size="small" type="info" effect="plain" style="margin-left:8px">报送均为模拟</el-tag>
      </template>
    </el-page-header>
    <div class="mb-16"><el-text type="info" size="small">预警查询与处置（风、管） · 提交监测 · 风控对话 · 管理员只读无处置按钮</el-text></div>


    <ChatWorkspace
      ref="chatRef"
      agent-name="风控监测"
      agent-subtitle="查预警 · 处置 · 模拟报送"
      agent-type="risk"
      :icon="ShieldAlert"
      color="#dc2626"
      :welcome="welcome"
      :suggestions="suggestions"
      :question-groups="questionGroups"
      placeholder="输入查预警、处置或报送请求，如「查一下未处理的预警」…"
      @stream-error="onStreamError"
      @alert-open="openAlert"
    >
      <template #context>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Zap :size="15" /> 提交监测</h3>
              <el-tag size="small" type="warning" effect="plain">会写入真实数据</el-tag>
            </div>
          </template>
          <el-form ref="monitorFormRef" :model="monitorForm" :rules="monitorRules" label-position="top" size="small">
            <el-row :gutter="10">
              <el-col :span="12">
                <el-form-item label="客户" prop="customer_id">
                  <CustomerSelect v-model="monitorForm.customer_id" width="100%" placeholder="输入或选择客户编号" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="交易类型" prop="transaction_type">
                  <el-select v-model="monitorForm.transaction_type" style="width:100%">
                    <el-option v-for="t in ['申购', '赎回', '转账', '分红', '定投']" :key="t" :value="t" :label="t" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="方向">
                  <el-select v-model="monitorForm.direction" style="width:100%">
                    <el-option value="转入" label="转入" />
                    <el-option value="转出" label="转出" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="金额（元）" prop="amount">
                  <el-input v-model="monitorForm.amount" placeholder="如 150000" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="交易时间">
                  <el-date-picker v-model="monitorForm.timestamp" type="datetime" format="YYYY-MM-DD HH:mm" value-format="YYYY-MM-DDTHH:mm" placeholder="默认当前" style="width:100%" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="资金渠道">
                  <el-select v-model="monitorForm.fund_channel" style="width:100%">
                    <el-option value="账户" label="账户" />
                    <el-option value="现金" label="现金" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="对手方户名">
                  <el-input v-model="monitorForm.counterparty_name" placeholder="可空" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="对手方账号">
                  <el-input v-model="monitorForm.counterparty_account" placeholder="可空" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="对手方地区">
                  <el-input v-model="monitorForm.counterparty_region" placeholder="如 中国" />
                </el-form-item>
              </el-col>
              <el-col :span="24">
                <el-button type="primary" :loading="monitoring" style="width:100%" @click="submitMonitor">
                  <Radio :size="13" style="margin-right:4px" />提交并监测
                </el-button>
              </el-col>
            </el-row>
          </el-form>
          <template v-if="monitorResult">
            <el-divider style="margin:14px 0 10px" />
            <div class="small strong mb-12">监测结果 · 流水号 {{ monitorResult.transaction_id }}<span v-if="monitorResult.already_monitored" class="tiny muted">（重复提交，返回当时结果）</span></div>
            <template v-if="monitorResult.hits?.length">
              <el-card v-for="h in monitorResult.hits" :key="h.rule_id" shadow="never" class="mb-12" style="border-left:3px solid #dc2626">
                <div class="row small wrap"><b class="mono">{{ h.rule_id }}</b><span>{{ h.rule_name }}</span><el-tag size="small" type="danger" effect="plain">{{ h.risk_level }}</el-tag></div>
                <div class="tiny muted mt-8">{{ h.detail }}</div>
              </el-card>
              <el-alert v-if="monitorResult.alert" type="error" :closable="false" show-icon class="mb-12">
                <template #title>
                  <span style="font-size:12.5px">
                    已生成{{ LEVEL_LABEL[monitorResult.alert.alert_level] || '' }}色待核查线索
                    <b class="mono">{{ monitorResult.alert.alert_no }}</b>
                    · 置信度 {{ Number(monitorResult.alert.confidence).toFixed(2) }}
                    <template v-if="monitorResult.alert.work_order_no"> · 关联工单 {{ monitorResult.alert.work_order_no }}</template>
                  </span>
                </template>
                <el-button size="small" type="danger" plain style="margin-top:8px" @click="openAlert(monitorResult.alert.alert_id)">打开详情</el-button>
              </el-alert>
            </template>
            <el-alert v-else type="success" :closable="false" show-icon title="未命中任何规则，未生成待核查线索" />
          </template>
        </el-card>

        <el-card shadow="never">
          <template #header>
            <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><UsersRound :size="15" /> 3 类意图与权限</h3>
          </template>
          <div v-for="it in intents" :key="it[0]" style="padding:7px 0;border-bottom:1px dashed var(--border)">
            <div class="row between"><span class="strong small">{{ it[0] }}</span><el-tag size="small" type="info" effect="plain" class="mono">{{ it[1] }}</el-tag></div>
            <div class="tiny muted" style="margin-top:3px">{{ it[2] }}</div>
          </div>
          <el-alert class="mt-12" type="info" :closable="false" show-icon>
            <template #title><span style="font-size:11px">管理员可对话与查询，但无处置、报送权限；处置按钮仅风控专员可用。</span></template>
          </el-alert>
        </el-card>

        <el-card shadow="never">
          <template #header>
            <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><AlertTriangle :size="15" /> 口径说明</h3>
          </template>
          <div class="tiny" style="color:var(--text-secondary);line-height:1.9">
            · 待核查线索不等于可疑交易结论，也不等于已报送；「模拟报送」仅记录状态，未对接真实监管渠道（OQ-17）。<br>
            · 状态只能前进：未处理 → 处理中 → 已确认 / 已排除；报送只能在已确认之后（FR-605）。<br>
            · 确认与排除必须填写结论；规则命中的线索确认/排除后关联工单进入待审核。<br>
            · 处置按钮仅风控专员可见；管理员可查看列表与详情，为只读。
          </div>
        </el-card>
      </template>
    </ChatWorkspace>

    <el-card shadow="never" class="mb-16">
      <template #header>
        <div class="row between" style="gap:12px;flex-wrap:wrap">
          <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><ShieldAlert :size="15" /> 待核查线索列表</h3>
          <el-tag size="small" type="info" effect="plain">按级别从高到低、时间从新到旧</el-tag>
        </div>
      </template>
      <el-form class="row" style="margin-bottom:12px" inline @submit.prevent>
        <el-form-item label="级别">
          <el-select v-model="filters.level" clearable placeholder="全部" style="width:110px" @change="applyFilters">
            <el-option value="red" label="红" />
            <el-option value="yellow" label="黄" />
            <el-option value="blue" label="蓝" />
          </el-select>
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="filters.status" clearable placeholder="全部" style="width:120px" @change="applyFilters">
            <el-option v-for="s in ['未处理', '处理中', '已确认', '已排除']" :key="s" :value="s" :label="s" />
          </el-select>
        </el-form-item>
        <el-form-item label="来源">
          <el-select v-model="filters.source" clearable placeholder="全部" style="width:130px" @change="applyFilters">
            <el-option value="规则命中" label="规则命中" />
            <el-option value="可疑意图" label="可疑意图" />
          </el-select>
        </el-form-item>
        <el-form-item label="客户编号">
          <el-input v-model="filters.customer_id" clearable placeholder="数字 ID" style="width:110px" @keyup.enter="applyFilters" />
        </el-form-item>
        <el-form-item label="时间">
          <el-date-picker v-model="filters.date_range" type="datetimerange" range-separator="至" start-placeholder="开始" end-placeholder="结束" style="width:320px" @change="applyFilters" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" plain @click="applyFilters">查询</el-button>
          <el-button @click="resetFilters">重置</el-button>
        </el-form-item>
      </el-form>
      <el-table v-loading="loading" :data="alerts" style="width:100%" :row-style="{ cursor: 'pointer' }" @row-click="openRow">
        <el-table-column label="编号" min-width="190">
          <template #default="{ row }"><span class="mono tiny">{{ row.alert_no }}</span></template>
        </el-table-column>
        <el-table-column label="客户" width="110">
          <template #default="{ row }">{{ row.customer?.customer_name || '—' }}</template>
        </el-table-column>
        <el-table-column label="类型" width="110">
          <template #default="{ row }">{{ row.alert_type || '—' }}</template>
        </el-table-column>
        <el-table-column label="级别" width="76" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="LEVEL_TAG[row.alert_level] || 'info'">{{ LEVEL_LABEL[row.alert_level] || row.alert_level }}色</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="置信度" width="86" align="right">
          <template #default="{ row }"><span class="num">{{ row.confidence != null ? Number(row.confidence).toFixed(2) : '—' }}</span></template>
        </el-table-column>
        <el-table-column label="命中规则" min-width="130">
          <template #default="{ row }">
            <template v-if="row.rule_ids?.length">
              <el-tag v-for="r in row.rule_ids.slice(0, 2)" :key="r" size="small" type="info" effect="plain" class="mono" style="margin-right:4px">{{ r }}</el-tag>
              <span v-if="row.rule_ids.length > 2" class="tiny muted">+{{ row.rule_ids.length - 2 }}</span>
            </template>
            <span v-else class="tiny muted">{{ row.alert_source || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90" align="center">
          <template #default="{ row }"><el-tag size="small" :type="STATUS_TAG[row.status] || 'info'">{{ row.status }}</el-tag></template>
        </el-table-column>
        <el-table-column label="报送状态" width="96" align="center">
          <template #default="{ row }">
            <el-tag v-if="row.report_status === '模拟报送'" size="small" type="warning" effect="plain">模拟报送</el-tag>
            <span v-else class="tiny muted">{{ row.report_status || '未上报' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="时间" width="160" align="right">
          <template #default="{ row }"><span class="tiny">{{ fmtTime(row.create_time) }}</span></template>
        </el-table-column>
        <template #empty><el-empty :image-size="64" description="暂无符合条件的待核查线索" /></template>
      </el-table>
      <div class="row" style="justify-content:flex-end;margin-top:12px">
        <el-pagination
          background
          layout="total, prev, pager, next"
          :total="total"
          :page-size="pageSize"
          :current-page="page"
          @current-change="onPageChange"
        />
      </div>
    </el-card>

    <el-drawer v-model="drawerOpen" title="待核查线索详情" size="min(560px, 100%)">
      <div v-loading="detailLoading" style="min-height:200px">
        <template v-if="detail">
          <div class="row wrap" style="gap:8px">
            <el-tag size="small" :type="LEVEL_TAG[detail.alert_level] || 'info'">{{ LEVEL_LABEL[detail.alert_level] || detail.alert_level }}色</el-tag>
            <el-tag size="small" :type="STATUS_TAG[detail.status] || 'info'">{{ detail.status }}</el-tag>
            <el-tag v-if="detail.report_status === '模拟报送'" size="small" type="warning" effect="plain">模拟报送</el-tag>
            <el-tag v-else size="small" type="info" effect="plain">{{ detail.report_status || '未上报' }}</el-tag>
            <el-tag size="small" type="info" effect="plain">置信度 {{ detail.confidence != null ? Number(detail.confidence).toFixed(2) : '—' }}</el-tag>
          </div>
          <h2 style="font-size:16px;margin:12px 0 4px;color:var(--navy-900)">{{ detail.alert_type }} · {{ detail.customer?.customer_name || '—' }}</h2>
          <div class="tiny muted">{{ detail.alert_no }} · {{ fmtTime(detail.create_time) }} · 规则版本 {{ detail.rule_version || '—' }} · 来源 {{ detail.alert_source || '规则命中' }}</div>

          <h3 style="display:flex;align-items:center;gap:8px;font-size:13.5px;margin:18px 0 10px;color:var(--navy-900)"><AlertTriangle :size="14" /> 触发明细</h3>
          <template v-if="detailHits.length">
            <el-card v-for="h in detailHits" :key="h.rule_id" shadow="never" class="mb-12" style="border-left:3px solid #dc2626">
              <div class="row small wrap"><b class="mono">{{ h.rule_id }}</b><span>{{ h.rule_name }}</span><el-tag size="small" type="danger" effect="plain">{{ h.risk_level }}</el-tag></div>
              <div class="tiny muted mt-8">{{ h.detail }}</div>
            </el-card>
          </template>
          <el-descriptions v-else-if="detail.trigger_detail" :column="1" border size="small" class="mb-12">
            <el-descriptions-item v-for="(v, k) in detail.trigger_detail" :key="k">
              <template #label>{{ k }}</template>
              <span style="white-space:pre-wrap">{{ typeof v === 'object' ? JSON.stringify(v) : v }}</span>
            </el-descriptions-item>
          </el-descriptions>
          <el-alert v-else type="info" :closable="false" title="无触发明细" class="mb-12" />

          <template v-if="detail.history_hits?.length">
            <h3 style="display:flex;align-items:center;gap:8px;font-size:13.5px;margin:18px 0 10px;color:var(--navy-900)"><Clock3 :size="14" /> 30 天同类历史（{{ detail.history_hits.length }}）</h3>
            <el-table :data="detail.history_hits" size="small" style="width:100%" class="mb-12">
              <el-table-column prop="alert_id" label="预警 ID" width="90" />
              <el-table-column prop="rule" label="规则" min-width="100">
                <template #default="{ row }"><span class="mono tiny">{{ row.rule }}</span></template>
              </el-table-column>
            </el-table>
          </template>

          <template v-if="detail.transactions?.length">
            <h3 style="display:flex;align-items:center;gap:8px;font-size:13.5px;margin:18px 0 10px;color:var(--navy-900)"><Send :size="14" /> 关联交易（{{ detail.transactions.length }}）</h3>
            <el-table :data="detail.transactions" size="small" style="width:100%" class="mb-12">
              <el-table-column label="流水号" min-width="120">
                <template #default="{ row }"><span class="mono tiny">{{ row.transaction_no || row.transaction_id }}</span></template>
              </el-table-column>
              <el-table-column label="类型" width="90" align="center">
                <template #default="{ row }">{{ row.transaction_type || '—' }}{{ row.direction ? `·${row.direction}` : '' }}</template>
              </el-table-column>
              <el-table-column label="金额（元）" width="110" align="right">
                <template #default="{ row }"><span class="num">{{ row.amount ?? '—' }}</span></template>
              </el-table-column>
              <el-table-column label="对手方" min-width="110">
                <template #default="{ row }"><span class="tiny">{{ row.counterparty_name || '—' }}<template v-if="row.counterparty_account"> · {{ row.counterparty_account }}</template></span></template>
              </el-table-column>
              <el-table-column label="交易时间" width="150" align="right">
                <template #default="{ row }"><span class="tiny">{{ fmtTime(row.trade_time) }}</span></template>
              </el-table-column>
            </el-table>
          </template>

          <h3 style="display:flex;align-items:center;gap:8px;font-size:13.5px;margin:18px 0 10px;color:var(--navy-900)"><ShieldAlert :size="14" /> 关联工单</h3>
          <el-descriptions v-if="detail.work_order" :column="1" border size="small" class="mb-12">
            <el-descriptions-item label="工单号"><span class="mono tiny">{{ detail.work_order.work_order_no }}</span></el-descriptions-item>
            <el-descriptions-item label="类型">{{ detail.work_order.order_type }}<template v-if="detail.work_order.sub_type"> · {{ detail.work_order.sub_type }}</template></el-descriptions-item>
            <el-descriptions-item label="状态">{{ detail.work_order.status }} · {{ detail.work_order.current_node }}</el-descriptions-item>
          </el-descriptions>
          <el-alert v-else type="info" :closable="false" title="无关联工单（可疑意图来源不生成工单）" class="mb-12" />

          <h3 style="display:flex;align-items:center;gap:8px;font-size:13.5px;margin:18px 0 10px;color:var(--navy-900)"><CheckCircle2 :size="14" /> 处置记录</h3>
          <template v-if="detail.handle_records?.length">
            <el-descriptions v-for="(r, i) in detail.handle_records" :key="i" :column="1" border size="small" class="mb-12">
              <el-descriptions-item label="动作">{{ ACTION_LABEL[r.action] || r.action }} → {{ r.status }}</el-descriptions-item>
              <el-descriptions-item label="结论"><span style="white-space:pre-wrap">{{ r.handle_result }}</span></el-descriptions-item>
              <el-descriptions-item label="时间">{{ fmtTime(r.handle_time) }}</el-descriptions-item>
            </el-descriptions>
          </template>
          <el-alert v-else type="info" :closable="false" title="暂无终态处置记录（开始处理不留痕）" class="mb-12" />

          <el-alert type="info" :closable="false" class="mt-12">
            <template #title><span style="font-size:11.5px">待核查线索不等于可疑交易结论，也不等于已报送；模拟报送仅记录状态，未对接真实监管渠道（OQ-17）。</span></template>
          </el-alert>

          <div v-if="isRiskOfficer" class="row wrap mt-16" style="gap:8px">
            <el-button v-if="canStart" type="primary" :loading="acting" @click="startHandle"><Clock3 :size="14" style="margin-right:3px" /> 开始处理</el-button>
            <template v-if="canSettle">
              <el-button type="danger" plain :loading="acting" @click="settle('confirm')"><CheckCircle2 :size="14" style="margin-right:3px" /> 确认</el-button>
              <el-button :loading="acting" @click="settle('dismiss')"><XCircle :size="14" style="margin-right:3px" /> 排除</el-button>
            </template>
            <el-button v-if="canReport" type="warning" plain :loading="acting" @click="report"><Send :size="14" style="margin-right:3px" /> 模拟报送</el-button>
            <span v-if="['已确认', '已排除'].includes(detail.status) && !canReport" class="tiny muted">已终态，状态不可再修改</span>
          </div>
          <el-alert v-else type="info" :closable="false" class="mt-16" title="管理员为只读视图：处置与报送仅风控专员可操作" />
        </template>
      </div>
    </el-drawer>
  </div>
</template>
