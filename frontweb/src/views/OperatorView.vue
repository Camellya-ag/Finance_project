<script setup>
import { ref, computed, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowLeftRight, ShieldCheck, ClipboardCheck, History, UserRoundCheck,
  ShieldAlert, FlaskConical,
} from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import api from '../api/index.js'
import { store } from '../store'
import {
  intentTestSet, amountBoundaryCases, CONFIRM_THRESHOLDS,
  resolveCustomerFromText, findCustomerByToken, findCustomerByPhoneSuffix,
  extractAmount, extractShares, formatMinor, exceedThreshold,
} from '../api/fixtures.js'
import { requestId, nowText } from '../utils/common.js'

const router = useRouter()
const chatRef = ref(null)
const pendingReq = ref(null)
const pendingConfirm = ref(null)
const showConfirmModal = ref(false)
const lastIdempotencyKey = ref('')
const intentResult = ref(null)
const boundaryResult = ref(null)
const mappingResult = ref(null)
const nowTs = ref(Date.now())
const timer = setInterval(() => { nowTs.value = Date.now() }, 1000)
onUnmounted(() => clearInterval(timer))

const initialMessages = [
  { id: 'op-0', role: 'assistant', time: '14:28', blocks: [{ type: 'text', content: '您好，我是业务操作助手。支持申购、赎回、转账、风评重做、信息更新、产品查询、可疑上报与工单创建 8 类意图。写操作会经过参数提取、客户归属校验、RBAC、适当性校验与必要的二次确认。' }] },
]
const suggestions = [
  '帮客户A申购10万XX稳健增利债券A',
  '给客户B重新做风险测评',
  '把客户A的50万转到客户B',
  '为客户A创建投诉建议工单',
]

const intentMeta = {
  purchase: { label: '产品申购', threshold: CONFIRM_THRESHOLDS.purchase, param: '金额' },
  redeem: { label: '产品赎回', threshold: CONFIRM_THRESHOLDS.redeem, param: '份额' },
  transfer: { label: '客户转账', threshold: CONFIRM_THRESHOLDS.transfer, param: '金额' },
  risk_reassess: { label: '风评重做', threshold: Infinity, param: '' },
  info_update: { label: '信息更新', threshold: Infinity, param: '' },
  product_query: { label: '产品查询', threshold: Infinity, param: '' },
  suspicious_report: { label: '可疑上报', threshold: Infinity, param: '' },
  workorder_create: { label: '工单创建', threshold: Infinity, param: '' },
}

const intentPatterns = [
  ['risk_reassess', /风险测评|风评|重新测评|重做测评|重测/],
  ['suspicious_report', /可疑|上报.*交易|洗钱线索/],
  ['workorder_create', /工单|投诉|建议单/],
  ['info_update', /手机号|联系电话|联系信息|邮箱|地址.*(改|更新)|信息变更|修改.*(手机|地址|邮箱)/],
  ['transfer', /转账|转到|转给|汇给/],
  ['redeem', /赎回/],
  ['purchase', /申购|购买|买入|购入/],
  ['product_query', /起投|净值|产品.*(查询|详情)|查产品|产品列表/],
]

function detectIntent(q) {
  for (const [intent, re] of intentPatterns) if (re.test(q)) return intent
  return null
}

function resolveCustomer(q, pending) {
  const phoneSuffix = q.match(/(\d{4})(?=\D|$)/)?.[1] || ''
  if (pending?.ambiguous) {
    if (!phoneSuffix) return { id: null, ambiguous: true, name: pending.name }
    const hit = findCustomerByPhoneSuffix(phoneSuffix)
    if (!hit) return { id: null, ambiguous: true, name: pending.name }
    return { id: hit.id, ambiguous: false, name: hit.name }
  }
  const found = resolveCustomerFromText(q, { phoneSuffix })
  if (found) return found
  return { id: pending?.customerId || null, ambiguous: false }
}

function counterpartyOf(q) {
  const m = q.match(/(?:转到|转给|汇给|向)\s*(客户\s*[a-e]|[\u4e00-\u9fa5]{2,4})/i)
  if (!m) return null
  const hit = findCustomerByToken(m[1])
  return hit ? hit.id : null
}


function execute(ctx) {
  // 幂等键 = 一次提交请求的标识（接口头 Idempotency-Key），不是业务参数摘要。
  // 新请求生成新键；确认连点 / 网络重试 /「重放上一笔请求」显式传入同一个键。
  const key = ctx.key || requestId()
  lastIdempotencyKey.value = key
  const idem = store.registerIdempotency(key)
  const serial = idem.value.serial
  if (idem.duplicate && idem.value.status === 'done') {
    store.recordAudit('idempotent_hit', { key, serial }, '重复提交返回原流水')
    return [{ type: 'result', title: '重复提交命中幂等键', rows: [['原流水号', serial], ['说明', '未产生第二条流水'], ['幂等键', key]] }]
  }
  const workOrder = `WO${nowText().slice(0, 10).replace(/-/g, '')}${serial.slice(-4)}`
  store.completeIdempotency(key, { serial, workOrder })
  const displayValue = formatMinor(ctx.valueMinor, ctx.intent === 'redeem')
  store.recordAudit('business_accept', { intent: ctx.intent, customerId: ctx.customerId, product: ctx.product.code, amount: displayValue, key }, `受理成功 ${serial}`)
  const blocks = [
    { type: 'result', title: '操作已受理', rows: [...ctx.rows, ['流水号', serial], ['状态', '已受理 · 待清算'], ['工单', workOrder]] },
  ]
  if (ctx.valueMinor > 50000 * 100 && ['purchase', 'transfer'].includes(ctx.intent)) {
    store.publishEvent('large_transaction', { customer_id: ctx.customerId, amount: displayValue, intent: ctx.intent, serial })
    blocks.push({ type: 'notice', tone: 'gold', content: '金额超过 5 万元，已发布 event:large_transaction，风控 Agent 将匹配反洗钱规则。' })
  }
  return blocks
}

// 二次确认由服务端校验令牌、经办人与参数；页面只提交 confirm_token 并展示结果
async function onConfirm(block) {
  const res = await api.confirm({ confirm_token: block.token, operator: store.user?.name || '' })
  if (res.code !== 200) {
    store.notify(`${res.message} · trace_id: ${res.trace_id}`, 'error')
    chatRef.value?.pushAssistant([{ type: 'danger', content: `【${res.code}】${res.message}${res.trace_id ? ` · trace_id: ${res.trace_id}` : ''}` }])
    return
  }
  chatRef.value?.pushAssistant([{ type: 'result', title: '二次确认通过', rows: [
    ['状态', '已确认'], ['流水号', res.data?.transaction_no || '—'], ['校验方', '服务端'],
  ] }])
  store.notify('二次确认通过，流水与工单已生成')
}

function onDecline(block) {
  chatRef.value?.pushAssistant([{ type: 'text', content: '操作已取消。未产生任何流水或工单。' }])
  store.notify('操作已取消', 'info')
}

function remaining() {
  if (!pendingConfirm.value) return ''
  const ms = Math.max(0, pendingConfirm.value.expiresAt - nowTs.value)
  return `${Math.floor(ms / 60000)}:${String(Math.floor(ms % 60000 / 1000)).padStart(2, '0')}`
}

function runIntentTest() {
  const results = intentTestSet.map((t) => ({ ...t, detected: detectIntent(t.text.toLowerCase()), ok: detectIntent(t.text.toLowerCase()) === t.intent }))
  intentResult.value = results
  const pass = results.filter((r) => r.ok).length
  store.notify(`指令测试集：${pass} / ${results.length} 正确（${Math.round(pass / results.length * 100)}%）`, pass === results.length ? 'success' : 'error')
  store.recordAudit('intent_test', {}, `意图识别正确率 ${pass}/${results.length}`)
}

// FR-504 阈值边界：整数分/份额比较 + 一句话完整转账指令（收款对象解析）均可重复验证
function runBoundaryTest() {
  const results = amountBoundaryCases.map((t) => {
    const q = t.text.toLowerCase()
    const intent = detectIntent(q)
    const minor = intent === 'redeem' ? extractShares(q) : extractAmount(q)
    const threshold = intentMeta[intent]?.threshold
    const needConfirm = Number.isFinite(threshold) ? exceedThreshold(minor, threshold, intent === 'redeem') : false
    const counterparty = intent === 'transfer' ? counterpartyOf(q) : null
    return {
      ...t, detected: intent, parsedMinor: minor, parsedDisplay: formatMinor(minor, intent === 'redeem'),
      needConfirm, counterparty,
      ok: intent === t.intent && minor === t.expectMinor && needConfirm === t.expectConfirm
        && (intent !== 'transfer' || Boolean(counterparty)),
    }
  })
  boundaryResult.value = results
  const pass = results.filter((r) => r.ok).length
  store.notify(`阈值边界用例：${pass} / ${results.length} 通过`, pass === results.length ? 'success' : 'error')
  store.recordAudit('boundary_test', {}, `金额/份额阈值边界 ${pass}/${results.length}`)
}

// 客户编号映射统一性：姓名 / 客户X 别名 / 手机号后 4 位都从同一张客户表查
function runMappingTest() {
  const cases = [
    { token: '客户d', expectId: 'D' },
    { token: '赵鹏', expectId: 'E' },
    { token: '客户e', expectId: 'E' },
    { token: '王建国', expectId: 'A' },
    { token: '13700131234', phoneSuffix: true, expectId: 'D' },
    { token: '张晓明', expectAmbiguous: true },
  ]
  const results = cases.map((t) => {
    const hit = t.phoneSuffix ? findCustomerByPhoneSuffix(t.token.slice(-4)) : findCustomerByToken(t.token)
    const ambiguous = t.expectAmbiguous ? resolveCustomerFromText(t.token)?.ambiguous === true : false
    const actualId = hit?.id || ''
    return {
      ...t, actualId: actualId || (ambiguous ? '需手机号后 4 位消歧' : '未命中'),
      ok: t.expectAmbiguous ? ambiguous : actualId === t.expectId,
    }
  })
  mappingResult.value = results
  const pass = results.filter((r) => r.ok).length
  store.notify(`客户映射校验：${pass} / ${results.length} 通过`, pass === results.length ? 'success' : 'error')
  store.recordAudit('mapping_test', {}, `客户编号映射 ${pass}/${results.length}`)
}

// 幂等复现：两次写请求携带同一个 Idempotency-Key，由服务端返回首次结果。
async function replayIdempotent() {
  const key = `IDEM-${requestId()}`
  const payload = { customer_id: 'A', amount: '50000', counterparty: '客户B' }
  const first = await api.transfer(payload, key)
  const second = await api.transfer(payload, key)
  if (first.code !== 200 || second.code !== 200) {
    const err = first.code !== 200 ? first : second
    chatRef.value?.pushAssistant([{ type: 'danger', content: `【${err.code}】${err.message}` }])
    store.notify(`幂等复现失败：${err.message}`, 'error')
    return
  }
  const same = first.data?.transaction_no === second.data?.transaction_no
  chatRef.value?.pushAssistant([{ type: 'result', title: same ? '幂等复现：重复提交返回首次结果' : '幂等复现异常', rows: [
    ['首次流水号', first.data?.transaction_no || '—'],
    ['重放流水号', second.data?.transaction_no || '—'],
    ['是否同一笔', same ? '是，未产生第二条流水' : '否'],
    ['服务端提示', second.message || '—'],
  ] }])
  store.notify(same ? '幂等校验通过：重放未产生新流水' : '幂等校验异常', same ? 'success' : 'error')
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">业务操作 Agent</h1>
        <p class="page-desc">NL2API · RBAC · 客户归属 · 适当性 · 二次确认 · 幂等与审计</p>
      </div>
      <div class="page-actions">
        <el-button @click="runIntentTest"><FlaskConical :size="14" style="margin-right:3px" /> 指令测试集</el-button>
        <el-button @click="runBoundaryTest">阈值边界</el-button>
        <el-button @click="runMappingTest">客户映射</el-button>
        <el-button @click="replayIdempotent">幂等复现</el-button>
        <el-tag size="small" type="warning"><ShieldCheck :size="12" style="margin-right:3px" /> 当前身份：{{ store.currentRole.label }}</el-tag>
      </div>
    </div>
    <el-card v-if="intentResult" class="mb-16" shadow="never">
      <template #header>
        <div class="row between" style="gap:12px;flex-wrap:wrap">
          <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><FlaskConical :size="15" /> 意图识别验收</h3>
          <el-tag size="small" :type="intentResult.every((r) => r.ok) ? 'success' : 'danger'">{{ intentResult.filter((r) => r.ok).length }} / {{ intentResult.length }} 正确</el-tag>
        </div>
      </template>
      <el-row :gutter="16" style="row-gap:16px">
        <el-col v-for="(r, i) in intentResult" :key="i" :xs="24" :md="12">
          <div class="row between" style="padding:5px 0;border-bottom:1px dashed var(--border)">
            <span class="tiny" :style="{ color: r.ok ? '#166534' : '#b91c1c' }">{{ r.ok ? '✓' : '✗' }} {{ r.text }}</span>
            <span class="tiny muted">{{ r.detected || '未识别' }}</span>
          </div>
        </el-col>
      </el-row>
    </el-card>
    <el-card v-if="boundaryResult" class="mb-16" shadow="never">
      <template #header>
        <div class="row between" style="gap:12px;flex-wrap:wrap">
          <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><FlaskConical :size="15" /> 金额/份额阈值边界（FR-504）</h3>
          <el-tag size="small" :type="boundaryResult.every((r) => r.ok) ? 'success' : 'danger'">{{ boundaryResult.filter((r) => r.ok).length }} / {{ boundaryResult.length }} 通过</el-tag>
        </div>
      </template>
      <div v-for="(r, i) in boundaryResult" :key="i" class="row between" style="padding:6px 0;border-bottom:1px dashed var(--border)">
        <span class="tiny" :style="{ color: r.ok ? '#166534' : '#b91c1c' }">{{ r.ok ? '✓' : '✗' }} {{ r.text }}</span>
        <span class="tiny muted">解析 {{ r.parsedDisplay }} · 需确认 {{ r.needConfirm ? '是' : '否' }}（期望{{ r.expectConfirm ? '是' : '否' }}）<template v-if="r.intent === 'transfer'"> · 收款 {{ r.counterparty || '未解析' }}</template></span>
      </div>
    </el-card>
    <el-card v-if="mappingResult" class="mb-16" shadow="never">
      <template #header>
        <div class="row between" style="gap:12px;flex-wrap:wrap">
          <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><UserRoundCheck :size="15" /> 客户编号映射一致性</h3>
          <el-tag size="small" :type="mappingResult.every((r) => r.ok) ? 'success' : 'danger'">{{ mappingResult.filter((r) => r.ok).length }} / {{ mappingResult.length }} 通过</el-tag>
        </div>
      </template>
      <el-row :gutter="16" style="row-gap:16px">
        <el-col v-for="(r, i) in mappingResult" :key="i" :xs="24" :md="12">
          <div class="row between" style="padding:5px 0;border-bottom:1px dashed var(--border)">
            <span class="tiny" :style="{ color: r.ok ? '#166534' : '#b91c1c' }">{{ r.ok ? '✓' : '✗' }} {{ r.token }}</span>
            <span class="tiny muted">{{ r.actualId }} / 期望 {{ r.expectAmbiguous ? '消歧' : r.expectId }}</span>
          </div>
        </el-col>
      </el-row>
    </el-card>
    <ChatWorkspace
      ref="chatRef"
      agent-name="业务操作"
      agent-subtitle="权限校验 · 客户消歧 · 二次确认 · 审计留痕"
      :icon="ArrowLeftRight"
      color="#e08a0b"
      :initial-messages="initialMessages"
      :suggestions="suggestions"
      agent-type="operator"
      placeholder="用一句话描述要办理的业务…"
      @confirm="onConfirm"
      @decline="onDecline"
    >
      <template #context>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><ClipboardCheck :size="15" /> 8 类业务意图</h3>
            </div>
          </template>
          <div v-for="i in [
            ['申购', '理财顾问'], ['赎回', '理财顾问'], ['转账', '客户经理'], ['风评重做', '理财顾问'],
            ['信息更新', '客户经理'], ['产品查询', '理财顾问'], ['可疑上报', '风控专员'], ['工单创建', '客户经理'],
            ]" :key="i[0]" class="row between" style="padding:6px 0;border-bottom:1px dashed var(--border)">
            <span class="small strong">{{ i[0] }}</span><span class="tiny muted">{{ i[1] }}</span>
          </div>
        </el-card>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><UserRoundCheck :size="15" /> 二次确认阈值</h3>
            </div>
          </template>
          <el-descriptions :column="1" size="small" border>
            <el-descriptions-item><template #label>申购</template>&gt; ¥10,000</el-descriptions-item>
            <el-descriptions-item><template #label>赎回</template>&gt; 10,000 份</el-descriptions-item>
            <el-descriptions-item><template #label>转账</template>&gt; ¥50,000</el-descriptions-item>
          </el-descriptions>
          <el-alert class="mt-12" type="info" :closable="false" show-icon>
            <template #title><span style="font-size:11px">待确认记录绑定经办人、客户、参数摘要，5 分钟有效；超时、换人或参数变更均视为未确认。</span></template>
          </el-alert>
        </el-card>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><History :size="15" /> 最近操作（审计日志）</h3>
              <el-tag size="small" type="info" effect="plain">{{ store.auditLogs.length }} 条</el-tag>
            </div>
          </template>
          <el-empty v-if="!store.auditLogs.length" :image-size="64" description="暂无审计记录。发起一笔操作后将在此实时留痕。" />
          <div v-for="o in store.auditLogs.slice(0, 8)" :key="o.id" style="padding:7px 0;border-bottom:1px dashed var(--border)">
            <div class="row between"><span class="tiny muted">{{ o.time }} · {{ o.actor }}</span><el-tag size="small" :type="o.code === '403' || o.code === '400' ? 'danger' : 'success'">{{ o.code }}</el-tag></div>
            <div class="small mt-8">{{ o.action }} · {{ o.result }}</div>
          </div>
        </el-card>
      </template>
    </ChatWorkspace>
    <el-dialog v-model="showConfirmModal" width="min(520px, 94vw)">
      <template #header>
        <div v-if="pendingConfirm" class="row" style="gap:10px;align-items:flex-start">
          <ShieldAlert :size="20" color="#977523" />
          <div><div class="strong" style="font-size:15px;color:var(--navy-900)">确认执行{{ intentMeta[pendingConfirm.intent].label }}？</div><div class="tiny muted" style="margin-top:4px">剩余时间 {{ remaining() }} · 超时需重新发起</div></div>
        </div>
      </template>
      <template v-if="pendingConfirm">
        <el-descriptions :column="1" size="small" border>
          <el-descriptions-item v-for="(row, i) in pendingConfirm.rows" :key="i"><template #label>{{ row[0] }}</template>{{ row[1] }}</el-descriptions-item>
        </el-descriptions>
        <el-alert class="mt-16" type="error" :closable="false" show-icon>
          <template #title><span style="font-size:11.5px">经办人：{{ pendingConfirm.operator }} · 换人确认或参数被改后确认均无效。确认后才生成流水与工单。</span></template>
        </el-alert>
      </template>
      <template #footer>
        <el-button @click="finishConfirm(false)">取消</el-button>
        <el-button color="#c9a84c" @click="finishConfirm(true)">确认执行</el-button>
      </template>
    </el-dialog>
  </div>
</template>
