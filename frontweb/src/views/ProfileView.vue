<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  UsersRound, Activity, Wallet, CalendarCheck,
  EyeOff, Eye, BadgeCheck, ClipboardCheck,
} from 'lucide-vue-next'
import api from '../api/index.js'
import { store } from '../store'
import { RISK_NAMES } from '../api/fixtures.js'

const router = useRouter()

// 维度满分与标签来源档位仅用于展示口径，不参与业务判断
const PROFILE_DIMENSIONS = [
  { key: '基础属性', max: 25 }, { key: '投资经验', max: 25 }, { key: '风险偏好', max: 30 }, { key: '行为异常', max: 20 },
]
const TAG_SOURCE_CONFIDENCE = { 风评问卷: 0.9, 'AI对话提取': 0.6, 用户自述: 0.4, 默认: 0.2 }

const emptyCustomer = {
  id: '', name: '', masked: '', customerLevel: '', age: '', professionalStatus: '',
  phone: '', idCard: '', bankCard: '', aumLabel: '', advisor: '', validUntil: '',
  tags: [], holdings: [], holdingTotal: 0, profileScores: {},
  questionnaireScore: 0, questionnaireCode: '', profileScore: 0, profileCode: '',
  formalCode: '', formalName: '', needManualReview: false,
}

// 客户身份只取自登录 Token；员工下拉严格按归属过滤
const selectedId = ref('')
function syncSelection() {
  const list = store.visibleCustomers
  if (list.length && !list.some((c) => c.id === selectedId.value)) selectedId.value = list[0].id
}
syncSelection()
watch(() => store.visibleCustomers.map((c) => c.id).join(','), syncSelection)
watch(() => store.role, syncSelection)

// 画像只来自服务端；证件/手机号/银行卡/姓名的掩码字段由服务端下发（OQ-16），前端不二次脱敏
const customer = ref({ ...emptyCustomer })
const apiError = ref('')

function checkRes(res, action) {
  if (res?.code === 200) return true
  apiError.value = res?.network_error
    ? `${action}失败：网络异常，请稍后重试 · trace_id: ${res.trace_id || '—'}`
    : `${action}失败（${res?.code ?? '—'}）：${res?.message || '请求失败'} · trace_id: ${res?.trace_id || '—'}`
  store.notify(apiError.value, 'error')
  return false
}

async function loadProfile() {
  const id = store.isStaff ? selectedId.value : store.customerId
  if (!id) return
  apiError.value = ''
  const res = await api.profile(id)
  if (!checkRes(res, '加载客户画像')) return
  customer.value = { ...emptyCustomer, ...(res.data || {}) }
}
onMounted(loadProfile)
watch(selectedId, loadProfile)
watch(() => store.customerId, loadProfile)

const view = computed(() => {
  const c = customer.value
  return {
    displayName: c.masked || c.name || '—',
    idCard: c.idCard || '—',
    phone: c.phone || '—',
    bankCard: c.bankCard || '—',
    amountVisible: store.isStaff ? (!c.amount_masked && !store.maskedView) : true,
  }
})
const denied = ref('')
function selectCustomer(id) {
  const err = store.checkOwnership(id)
  if (err) { denied.value = err.message; return }
  denied.value = ''
  selectedId.value = id
}

// 风评结果按 customerId 存储；问卷提交后立即反映到画像
const assessment = computed(() => store.assessments[customer.value.id] || null)
const qScore = computed(() => assessment.value?.questionnaireScore ?? customer.value.questionnaireScore)
const qCode = computed(() => assessment.value?.questionnaireCode ?? customer.value.questionnaireCode)
const pScore = computed(() => assessment.value?.profileScore ?? customer.value.profileScore)
const pCode = computed(() => assessment.value?.profileCode ?? customer.value.profileCode)
const formalCode = computed(() => assessment.value?.formalCode ?? customer.value.formalCode)
const formalName = computed(() => RISK_NAMES[formalCode.value] || customer.value.formalName)
const needReview = computed(() => assessment.value?.needManualReview ?? customer.value.needManualReview)
const validUntil = computed(() => assessment.value?.validUntil ?? customer.value.validUntil)
const createdAt = computed(() => assessment.value?.createdAt || '2026-06-20 10:00:00')

// 问卷提交后画像缓存失效提示（种子数据的 createdAt 固定为 2026-06-20）
const invalidatedIds = ref(new Set())
watch(() => [customer.value.id, store.assessments[customer.value.id]?.createdAt], ([id, val], [oldId, oldVal]) => {
  if (id === oldId && oldVal && val && val !== oldVal) {
    const s = new Set(invalidatedIds.value)
    s.add(id)
    invalidatedIds.value = s
  }
}, { flush: 'post' })
const showCacheNotice = computed(() =>
  invalidatedIds.value.has(customer.value.id) ||
  (assessment.value?.createdAt && assessment.value.createdAt !== '2026-06-20 10:00:00'))

const dimensions = computed(() => PROFILE_DIMENSIONS.map((d) => ({
  key: d.key,
  max: d.max,
  score: customer.value.profileScores[d.key] ?? 0,
})))
const levelItems = computed(() => {
  const items = [
    { label: '问卷等级', value: qCode.value, sub: `${qScore.value} 分 · ${RISK_NAMES[qCode.value] || ''}`, tone: 'tag-blue' },
  ]
  if (store.isStaff) {
    items.push({ label: '研判等级', value: pCode.value, sub: `${pScore.value} 分 · 四维直接相加`, tone: 'tag-purple' })
  }
  items.push({ label: '正式等级（取保守）', value: formalCode.value, sub: `${formalName.value} · 以此为准`, tone: 'tag-gold' })
  if (store.isStaff) {
    items.push({
      label: '人工复核', value: needReview.value ? '需复核' : '无需复核',
      sub: needReview.value ? '问卷等级与研判等级不一致' : '问卷等级与研判等级一致',
      tone: needReview.value ? 'tag-red' : 'tag-green',
    })
  }
  return items
})
// 原 .tag-* 色调映射为 el-tag 的 type / effect（green→success 等，gold/gray → plain）
const TAG_TYPE = {
  'tag-blue': 'primary', 'tag-purple': 'info', 'tag-gold': 'warning',
  'tag-red': 'danger', 'tag-green': 'success', 'tag-gray': 'info',
}
const TAG_EFFECT = { 'tag-gold': 'plain', 'tag-gray': 'plain' }
const tagType = (tone) => TAG_TYPE[tone] || 'info'
const tagEffect = (tone) => TAG_EFFECT[tone] || 'light'
const sourceLegend = computed(() => Object.entries(TAG_SOURCE_CONFIDENCE).map(([k, v]) => `${k} ${v}`).join(' / '))
const holdingTotal = computed(() => customer.value.holdingTotal || customer.value.holdings.reduce((s, h) => s + h.value, 0))
const industries = computed(() => [...new Set(customer.value.holdings.map((h) => h.industry))])

function shiftDate(dateStr, days) {
  const d = new Date(`${String(dateStr || '2026-06-20').slice(0, 10)}T00:00:00`)
  if (Number.isNaN(d.getTime())) return '2026-06-20'
  d.setDate(d.getDate() + days)
  return d.toISOString().slice(0, 10)
}

// 时间线由风评结果、标签与持仓实时拼装，不写死
const timeline = computed(() => {
  const base = createdAt.value
  const events = [
    {
      date: base.slice(0, 10), title: '风评问卷提交', color: '#16a34a',
      desc: `${qCode.value} · ${RISK_NAMES[qCode.value] || ''} · 问卷 ${qScore.value} 分` +
        (store.isStaff ? ` · 研判 ${pScore.value} 分（${pCode.value}）· 正式 ${formalCode.value}` : ''),
    },
  ]
  if (store.isStaff && needReview.value) {
    events.push({ date: base.slice(0, 10), title: '人工复核标记', color: '#dc2626', desc: '问卷等级与研判等级不一致，正式等级取更保守者' })
  }
  customer.value.tags.slice(0, 2).forEach((t, i) => {
    events.push({
      date: shiftDate(base, -120 - i * 95), title: '画像标签更新', color: '#c9a84c',
      desc: `新增「${t.label}」（${t.source} · ${(t.confidence * 100).toFixed(0)}%）`,
    })
  })
  events.push({
    date: shiftDate(base, -45), title: '持仓分析完成', color: '#2f6bff',
    desc: `${customer.value.holdings.length} 只产品 · 持仓合计 ${(holdingTotal.value / 10000).toFixed(0)} 万 · 穿透 ${industries.value.length} 个行业`,
  })
  return events.sort((a, b) => b.date.localeCompare(a.date))
})

function money(value) {
  return Number(value || 0).toLocaleString('zh-CN')
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">客户画像</h1>
        <p class="page-desc">四维研判得分相加 · 问卷/研判/正式三等级 · 来源置信度 · 角色化脱敏</p>
      </div>
      <div class="page-actions">
        <el-radio-group v-if="store.isStaff" :model-value="customer.id" size="small" @change="selectCustomer">
          <el-radio-button v-for="c in store.visibleCustomers" :key="c.id" :value="c.id">{{ c.id }} · {{ c.name }}</el-radio-button>
        </el-radio-group>
        <el-button v-if="store.can('assessment')" @click="router.push('/assessment')" color="#c9a84c"><ClipboardCheck :size="14" style="margin-right:3px" /> 风评问卷 / 重测</el-button>
        <el-button v-if="store.isStaff" @click="store.maskedView = !store.maskedView">
          <EyeOff v-if="store.maskedView" :size="14" style="margin-right:3px" /><Eye v-else :size="14" style="margin-right:3px" /> {{ store.maskedView ? '脱敏视图' : '完整视图' }}
        </el-button>
      </div>
    </div>

    <el-alert v-if="apiError" type="error" :closable="false" show-icon class="mb-16" style="font-size:11.5px" :title="apiError" />

    <el-alert v-if="denied" type="error" :closable="false" show-icon class="mb-16" style="font-size:11.5px" :title="denied" />

    <el-alert v-if="!store.isStaff" type="info" :closable="false" show-icon class="mb-16">
      <span>当前身份为客户，仅可查看本人画像（{{ customer.id }} · {{ view.displayName }}）；证件与手机号按规则脱敏，本人金额不掩码。</span>
    </el-alert>

    <el-alert v-if="showCacheNotice" type="warning" :closable="false" show-icon class="mb-16" style="font-size:11.5px">
      <span>画像缓存已失效（profile:{{ customer.id }} 已删除）：已按 {{ createdAt }} 提交的最新问卷结果重建画像，问卷等级 {{ qCode }}、正式等级 {{ formalCode }}。</span>
    </el-alert>

    <el-card class="mb-16">
      <div class="row wrap" style="gap:22px">
        <div class="avatar" style="width:56px;height:56px;font-size:20px;flex:0 0 56px">{{ view.displayName.slice(0,1) }}</div>
        <div style="flex:1;min-width:200px">
          <div class="row wrap" style="gap:10px">
            <h2 style="font-size:19px;margin:0;color:var(--navy-900)">{{ view.displayName }}</h2>
            <el-tag size="small" type="warning" effect="plain"><BadgeCheck :size="12" style="margin-right:3px" /> {{ customer.customerLevel }}</el-tag>
            <el-tag size="small" :type="formalCode === 'C1' ? 'success' : 'info'">{{ formalCode }} · {{ formalName }}</el-tag>
            <el-tag size="small" type="info" effect="plain">{{ customer.age }} 岁</el-tag>
          </div>
          <div v-if="customer.professionalStatus && customer.professionalStatus !== '—'" class="small mt-12" style="color:#8a6b1f">{{ customer.professionalStatus }}</div>
          <div class="row wrap tiny muted mt-12" style="gap:18px">
            <span>证件 {{ view.idCard }}</span>
            <span>手机 {{ view.phone }}</span>
            <span>银行卡 {{ view.bankCard }}</span>
            <span>归属顾问 {{ customer.advisor }}</span>
            <span>风评有效至 {{ validUntil }}</span>
          </div>
        </div>
        <div style="text-align:right">
          <div class="tiny muted">金融资产 AUM</div>
          <div style="font-size:24px;font-weight:700;color:var(--navy-900);margin-top:4px">{{ view.amountVisible ? '¥ ' + customer.aumLabel : '¥ ***' }}</div>
          <div class="tiny mt-8" style="color:var(--green)">● 持仓市值 {{ view.amountVisible ? '¥ ' + money(holdingTotal) : '***' }} · 与 AUM 口径不同</div>
        </div>
      </div>
    </el-card>

    <el-row class="mb-16" :gutter="16" style="row-gap:16px">
      <el-col v-for="item in levelItems" :key="item.label" :xs="24" :md="24 / levelItems.length">
        <el-card>
          <div class="small muted">{{ item.label }}</div>
          <div class="mt-8"><el-tag size="small" :type="tagType(item.tone)" :effect="tagEffect(item.tone)">{{ item.value }}</el-tag></div>
          <div class="tiny muted mt-8">{{ item.sub }}</div>
        </el-card>
      </el-col>
    </el-row>

    <el-row class="mb-16" :gutter="16" style="row-gap:16px">
      <el-col v-if="store.isStaff" :xs="24" :md="12">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between"><h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><Activity :size="15" /> 四维研判得分</h3><el-tag size="small" type="info" effect="plain">得分 / 满分 · 直接相加</el-tag></div>
          </template>
          <div style="padding:18px 22px 22px">
            <div v-for="d in dimensions" :key="d.key" class="mb-16">
              <div class="row between small" style="margin-bottom:8px"><span>{{ d.key }}</span><b>{{ d.score }}/{{ d.max }}</b></div>
              <el-progress :percentage="d.score / d.max * 100" :color="d.score / d.max > .8 ? '#16a34a' : d.score / d.max > .5 ? '#2f6bff' : '#c9a84c'" :show-text="false" :stroke-width="5" />
            </div>
            <div class="row between small mt-8 strong"><span>合计（满分 100）</span><span>{{ pScore }} 分 · {{ pCode }}</span></div>
            <el-alert type="info" :closable="false" show-icon class="mt-8" style="font-size:11.5px">
              <span>硬性熔断优先于综合评分：年龄 &lt;18 或 &gt;80 需特批；无收入且资产 &lt;1 万仅允许 R1–R2；风评过期禁止申购、仍允许赎回。</span>
            </el-alert>
          </div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="store.isStaff ? 12 : 24">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between"><h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><UsersRound :size="15" /> 画像标签与置信度</h3><el-tag size="small" type="primary">来源可追溯</el-tag></div>
          </template>
          <div style="padding:14px 22px 20px">
            <div v-for="t in customer.tags" :key="t.label" style="padding:9px 0;border-bottom:1px dashed var(--border)">
              <div class="row between"><span class="small strong">{{ t.label }}</span><span class="tiny muted">{{ t.source }} · {{ (t.confidence * 100).toFixed(0) }}%</span></div>
              <el-progress class="mt-8" :percentage="t.confidence * 100" :color="t.confidence > .85 ? '#16a34a' : t.confidence > .65 ? '#2f6bff' : '#c9a84c'" :show-text="false" :stroke-width="5" />
            </div>
            <div class="tiny muted mt-12">来源置信度：{{ sourceLegend }}</div>
            <div v-if="store.isStaff" class="tiny muted mt-8">冲突策略：高置信来源覆盖低置信 · 同源新覆盖旧 · 保留冲突记录</div>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-row :gutter="16" style="row-gap:16px">
      <el-col :xs="24" :md="14">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between">
              <h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><Wallet :size="15" /> 持仓概览</h3>
              <el-tag size="small" type="info" effect="plain">{{ customer.holdings.length }} 只 · 合计 {{ view.amountVisible ? '¥ ' + money(holdingTotal) : '***' }}</el-tag>
            </div>
          </template>
          <el-table :data="customer.holdings" style="width:100%">
            <el-table-column label="产品" min-width="130">
              <template #default="{ row }"><span class="strong">{{ row.name }}</span></template>
            </el-table-column>
            <el-table-column label="类型" width="90">
              <template #default="{ row }"><span class="small">{{ row.type }}</span></template>
            </el-table-column>
            <el-table-column label="市值" align="right" width="110">
              <template #default="{ row }"><span class="num">{{ view.amountVisible ? money(row.value) : '***' }}</span></template>
            </el-table-column>
            <el-table-column label="占比" width="120">
              <template #default="{ row }">
                <div class="row" style="gap:8px"><el-progress style="width:48px" :percentage="Math.min(row.ratio, 100)" color="var(--blue)" :show-text="false" :stroke-width="5" /><span class="tiny">{{ row.ratio }}%</span></div>
              </template>
            </el-table-column>
            <el-table-column label="收益率" align="right" width="90">
              <template #default="{ row }"><span style="color:var(--green);font-weight:700">{{ row.change }}</span></template>
            </el-table-column>
            <template #empty>暂无数据</template>
          </el-table>
          <div class="tiny muted" style="padding:10px 18px 16px">占比 = 单只市值 ÷ 持仓合计（合计 100%）；持仓市值为 {{ view.amountVisible ? money(holdingTotal) + ' 元' : '***' }}，不等同于 AUM {{ customer.aumLabel }}。</div>
        </el-card>
      </el-col>
      <el-col :xs="24" :md="10">
        <el-card :body-style="{ padding: '0' }">
          <template #header>
            <div class="between"><h3 class="row strong" style="font-size:14px;margin:0;color:var(--navy-800)"><CalendarCheck :size="15" /> 画像变更时间线</h3><el-tag size="small" type="info" effect="plain">与标签/风评联动</el-tag></div>
          </template>
          <div style="padding:16px 22px 20px">
            <div v-for="(t, i) in timeline" :key="i" class="row" style="align-items:flex-start;padding:8px 0">
              <div style="width:9px;height:9px;border-radius:50%;margin-top:5px;flex:0 0 9px" :style="{ background: t.color }"></div>
              <div style="flex:1;border-left:1px solid var(--border);padding-left:12px;margin-left:-2px">
                <div class="row between"><b class="small">{{ t.title }}</b><span class="tiny muted">{{ t.date }}</span></div>
                <div class="tiny muted mt-8">{{ t.desc }}</div>
              </div>
            </div>
          </div>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>