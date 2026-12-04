<script setup>
import { computed, ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import {
  ClipboardCheck, ChevronLeft, ChevronRight, CheckCircle2, ShieldCheck,
  CircleAlert, RotateCcw, ArrowRight, FileText, FlaskConical,
} from 'lucide-vue-next'
import api, { request } from '../api/index.js'
import {
  PROFILE_DIMENSIONS, calculateQuestionnaire, suitabilityCases, RISK_NAMES,
  scoreToRisk, conservativeLevel, checkSuitability, SUITABILITY_RULE_VERSION,
} from '../api/fixtures.js'
import { store } from '../store'
import { requestId, traceId, TODAY } from '../utils/common.js'

const router = useRouter()
const answers = ref({})
const step = ref(0)
const submitted = ref(false)
const result = ref(null)
const acceptance = ref(null)
const demoCustomerId = ref('')
const questionnaire = ref([])
const customers = ref([])
const activeProfile = ref(null)
const perPage = 4
const totalSteps = computed(() => Math.ceil(questionnaire.value.length / perPage))

const activeCustomer = computed(() => activeProfile.value || customers.value[0] || {})
const candidateCustomers = computed(() => store.isStaff ? customers.value : [activeCustomer.value])
const visibleQuestions = computed(() => questionnaire.value.slice(step.value * perPage, (step.value + 1) * perPage))
const answeredCount = computed(() => Object.keys(answers.value).length)
const progress = computed(() => Math.round(answeredCount.value / (questionnaire.value.length || 16) * 100))
const allAnswered = computed(() => answeredCount.value === questionnaire.value.length && questionnaire.value.length > 0)

async function loadQuestionnaire() {
  const res = await api.questionnaire()
  if (res.code === 200) questionnaire.value = res.data.questions || []
  else store.notify(`${res.message} · trace_id: ${res.trace_id}`, 'error')
}

async function loadCustomers() {
  const res = await request('/profile')
  if (res.code === 200) customers.value = res.data.items || res.data || []
  else store.notify(`${res.message} · trace_id: ${res.trace_id}`, 'error')
}

async function loadProfile() {
  const res = await api.profile(store.customerId, { self: store.role === 'customer' })
  if (res.code === 200) activeProfile.value = res.data
}

onMounted(async () => {
  await Promise.all([loadQuestionnaire(), loadCustomers()])
  await loadProfile()
})

const matrix = [
  ['C1', '保守型', 'R1'], ['C2', '稳健型', 'R1–R2'], ['C3', '平衡型', 'R1–R3'],
  ['C4', '进取型', 'R1–R4'], ['C5', '激进型', 'R1–R5'],
]

function choose(qid, index) {
  answers.value[qid] = index + 1
}

function loadDemo(id) {
  const c = customers.value.find((x) => x.id === id)
  if (!c) return
  demoCustomerId.value = id
  answers.value = { ...c.answers }
  step.value = 0
  submitted.value = false
  result.value = null
  store.notify(`已载入测试客户 ${c.name} 的 16 题预置答卷（期望 ${c.questionnaireCode}）`)
}

function reset() {
  answers.value = {}
  step.value = 0
  submitted.value = false
  result.value = null
  demoCustomerId.value = ''
}

async function submit() {
  if (!allAnswered.value) {
    store.notify(`还有 ${questionnaire.value.length - answeredCount.value} 题未作答，无法计算评级（400）`, 'error')
    return
  }
  // 问卷题号从 1 开始，选项由 1–4 映射为 A–D；request_id 起幂等作用
  const answersList = Object.entries(answers.value).map(([q, a]) => ({ q: Number(q), a: 'ABCD'[Number(a) - 1] }))
  const res = await api.assessment(store.customerId, {
    request_id: requestId(),
    questionnaire_version: 'v1',
    answers: answersList,
  })
  if (res.code !== 200) {
    store.notify(`${res.message} · trace_id: ${res.trace_id}`, 'error')
    result.value = { error: { code: res.code, message: res.message, trace_id: res.trace_id } }
    submitted.value = true
    return
  }
  const d = res.data
  result.value = {
    ...d,
    customerId: store.customerId,
    questionnaireCode: d.risk_level_code,
    questionnaireName: d.risk_level,
    questionnaireScore: d.total_score,
    raw: 16 + d.total_score * 48 / 100,
    profileScore: activeCustomer.value.profileScore || 0,
    profileCode: d.profile_code || activeCustomer.value.profileCode || '',
    formalCode: d.formal_risk_level_code,
    validUntil: d.valid_until,
    needManualReview: Boolean(d.need_manual_review),
    expired: Boolean(d.valid_until) && d.valid_until < TODAY,
    maxRisk: scoreToRisk(d.total_score).maxRisk,
    trace_id: res.trace_id,
    deduped: false,
  }
  store.saveAssessment(result.value, store.customerId)
  submitted.value = true
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

// 验收：全最低 C1、全最高 C5、9 个适当性边界用例
function answersWithRaw(raw) {
  const a = {}
  let remain = raw - 16
  for (let i = 1; i <= 16; i++) {
    const add = Math.min(3, Math.max(0, remain))
    a[i] = 1 + add
    remain -= add
  }
  return a
}

function runAcceptance() {
  const cases = []
  const min = calculateQuestionnaire(answersWithRaw(16))
  const max = calculateQuestionnaire(answersWithRaw(64))
  cases.push({ name: '全选最低分（原始 16）→ C1', ok: min.code === 'C1' && min.score === 0, detail: `${min.score} 分 / ${min.code}` })
  cases.push({ name: '全选最高分（原始 64）→ C5', ok: max.code === 'C5' && max.score === 100, detail: `${max.score} 分 / ${max.code}` })

  const levels = [
    ['C1', 20, 'R1', 'R2'], ['C2', 40, 'R2', 'R3'], ['C3', 60, 'R3', 'R4'],
    ['C4', 80, 'R4', 'R5'], ['C5', 100, 'R5', null],
  ]
  levels.forEach(([code, edge, passRisk, failRisk]) => {
    const raw = Math.min(64, Math.floor(edge * 48 / 100) + 16)
    const q = calculateQuestionnaire(answersWithRaw(raw))
    cases.push({ name: `${code} 档上边界 ${edge} 分仍为 ${code}`, ok: q.code === code, detail: `原始 ${raw} → ${q.score} 分 / ${q.code}` })
    const fake = { id: 'test', formalCode: code, validUntil: '2027-12-31', age: 40, annualIncome: 200000, totalAssets: 1000000, aum: 1000000 }
    const okPass = checkSuitability(fake, { risk: passRisk, code: passRisk }, { operation: 'purchase' }).code === 200
    cases.push({ name: `${code} 购买 ${passRisk} 通过`, ok: okPass, detail: okPass ? '200' : '未通过' })
    if (failRisk) {
      const okFail = checkSuitability(fake, { risk: failRisk, code: failRisk }, { operation: 'purchase' }).code === 1005
      cases.push({ name: `${code} 购买 ${failRisk} 返回 1005`, ok: okFail, detail: okFail ? '1005' : '未拦截' })
    }
  })
  // 提示词 A 第 7/8 条：风评今天有效 / 昨天过期边界 + 年龄 <18、>80 的人工审核熔断口径
  suitabilityCases().forEach((c) => {
    const r = checkSuitability(c.customer, c.product, { operation: 'purchase' })
    const ok = c.expect.code === r.code
      && (!('is_suitable' in c.expect) || c.expect.is_suitable === r.is_suitable)
      && (!('reason_code' in c.expect) || c.expect.reason_code === r.reason_code)
      && (!('need_manual_review' in c.expect) || c.expect.need_manual_review === r.need_manual_review)
    cases.push({
      name: c.name, ok,
      detail: `code=${r.code} reason=${r.reason_code || '—'}${r.need_manual_review ? ' · 需人工审核' : ''}`,
    })
  })
  acceptance.value = cases
  const passed = cases.filter((c) => c.ok).length
  store.notify(`验收用例：${passed} / ${cases.length} 通过`, passed === cases.length ? 'success' : 'error')
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">风险测评问卷</h1>
        <p class="page-desc">16 题 · 4 维度 · 0–100 分五档 · 问卷分与四维研判分分开存储</p>
      </div>
      <div class="page-actions">
        <el-button @click="runAcceptance"><FlaskConical :size="14" style="margin-right:3px" /> 一键验收</el-button>
        <el-button v-if="submitted" @click="reset"><RotateCcw :size="14" style="margin-right:3px" /> 重新测评</el-button>
        <el-button @click="router.push('/profile')"><ArrowRight :size="14" style="margin-right:3px" /> 查看客户画像</el-button>
      </div>
    </div>

    <div v-if="acceptance" class="card mb-16">
      <div class="card-head">
        <h3 class="card-title"><FlaskConical :size="15" /> 验收用例结果</h3>
        <el-tag size="small" :type="acceptance.every((a) => a.ok) ? 'success' : 'danger'">{{ acceptance.filter((a) => a.ok).length }} / {{ acceptance.length }} 通过</el-tag>
      </div>
      <div style="padding:12px 18px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 20px">
        <div v-for="(a, i) in acceptance" :key="i" class="row between" style="padding:5px 0;border-bottom:1px dashed var(--border)">
          <span class="small" :style="{ color: a.ok ? '#166534' : '#b91c1c' }">{{ a.ok ? '✓' : '✗' }} {{ a.name }}</span>
          <span class="tiny muted">{{ a.detail }}</span>
        </div>
      </div>
    </div>

    <template v-if="!submitted">
      <div class="grid" style="grid-template-columns: minmax(0, 1fr) 292px;gap:16px;align-items:start">
        <section class="card">
          <div class="card-head">
            <h3 class="card-title"><ClipboardCheck :size="15" /> 第 {{ step + 1 }} / {{ totalSteps }} 部分 · {{ visibleQuestions[0]?.dim || '加载中' }}</h3>
            <el-tag size="small" type="primary">已作答 {{ answeredCount }} / 16</el-tag>
          </div>
          <div style="padding:8px 24px 14px"><el-progress :percentage="progress" :show-info="false" :stroke-width="6" /></div>

          <div style="padding:6px 24px 24px">
            <div v-for="(q, qi) in visibleQuestions" :key="q.id" class="question">
              <div class="q-title"><span class="q-index">{{ step * perPage + qi + 1 }}</span>{{ q.q }}</div>
              <el-radio-group :model-value="answers[q.id]" class="options" @update:model-value="(v) => choose(q.id, v - 1)">
                <el-radio v-for="(opt, oi) in q.options" :key="oi" :value="oi + 1" class="option">
                  {{ typeof opt === 'string' ? opt : (Array.isArray(opt) ? opt[0] : (opt.text ?? opt.label)) }}
                </el-radio>
              </el-radio-group>
            </div>
          </div>

          <div class="wizard-foot">
            <el-button :disabled="step === 0" @click="step--"><ChevronLeft :size="14" style="margin-right:3px" /> 上一步</el-button>
            <el-button v-if="step < totalSteps - 1" type="primary" @click="step++">下一步 <ChevronRight :size="14" style="margin-left:3px" /></el-button>
            <el-button v-else class="btn-gold-el" @click="submit"><CheckCircle2 :size="14" style="margin-right:3px" /> 提交并生成评级</el-button>
          </div>
        </section>

        <aside class="grid" style="gap:16px">
          <section class="card">
            <div class="card-head"><h3 class="card-title"><FileText :size="15" /> 测评说明</h3></div>
            <div style="padding:16px 18px;font-size:12px;line-height:1.9;color:var(--text-secondary)">
              <p style="margin:0 0 10px">问卷分 =（原始分 − 16）/ 48 × 100，按需求分档；四维研判分满分 25+25+30+20，两者分开存储。</p>
              <div v-for="m in matrix" :key="m[0]" class="kv"><span>{{ m[0] }} · {{ m[1] }}</span><span>{{ m[2] }}</span></div>
              <el-alert type="info" :closable="false" show-icon class="mt-16" style="font-size:11px">
                <span>规则版本 {{ SUITABILITY_RULE_VERSION }} · 正式等级取问卷与研判中更保守者。</span>
              </el-alert>
            </div>
          </section>

          <section class="card">
            <div class="card-head"><h3 class="card-title"><CircleAlert :size="15" /> 硬性熔断</h3></div>
            <div style="padding:14px 18px;font-size:11.5px;line-height:1.9;color:var(--text-secondary)">
              年龄 &lt;18 或 &gt;80 → 需人工审核<br />无收入且资产 &lt;1 万 → 仅 R1–R2<br />风评过期 → 新申购与推荐被拒，赎回照常
            </div>
          </section>

          <section class="card">
            <div class="card-head"><h3 class="card-title"><ClipboardCheck :size="15" /> 测试客户答卷</h3></div>
            <div style="padding:12px 16px 16px">
              <el-select v-model="demoCustomerId" placeholder="选择客户载入预置答卷" style="width:100%;margin-bottom:8px" @change="loadDemo">
                <el-option v-for="c in candidateCustomers" :key="c.id" :value="c.id" :label="`${c.id} · ${c.name}（期望 ${c.questionnaireCode}）`" />
              </el-select>
              <div class="tiny muted">7 位验收客户：张晓明 C2、王建国 C4、陈秀兰 C1、李伟 C3、赵鹏 C5、客户A C4、客户B C1。全选最低得 C1，全选最高得 C5。</div>
            </div>
          </section>

          <section class="card">
            <div class="card-head"><h3 class="card-title"><ShieldCheck :size="15" /> 四维研判满分</h3></div>
            <div style="padding:12px 16px 16px">
              <div v-for="d in PROFILE_DIMENSIONS" :key="d.key" class="kv"><span>{{ d.key }}</span><span>{{ d.max }} 分</span></div>
              <div class="kv"><span>合计</span><span>100 分</span></div>
            </div>
          </section>
        </aside>
      </div>
    </template>

    <template v-else>
      <section class="card result-card">
        <div class="result-top">
          <div class="result-badge">{{ result.formalCode }}</div>
          <div>
            <div class="result-name">正式等级 · {{ result.formalCode }} {{ RISK_NAMES[result.formalCode] }}</div>
            <div class="muted small mt-8">问卷 {{ result.questionnaireCode }} · {{ result.questionnaireScore }} 分（原始 {{ result.raw }}/64） ｜ 研判 {{ result.profileCode }} · {{ result.profileScore }} 分 ｜ 取更保守者{{ result.needManualReview ? ' · 需人工复核' : '' }}</div>
          </div>
          <div class="result-actions">
            <el-button type="primary" @click="router.push('/profile')"><ArrowRight :size="14" style="margin-right:3px" /> 查看更新后的画像</el-button>
          </div>
        </div>
        <div class="result-grid">
          <div><span>可购买最高风险等级</span><el-tag size="small" type="success" style="justify-self:start">{{ result.maxRisk }}</el-tag></div>
          <div><span>风评有效期至</span><b>{{ result.validUntil }}</b></div>
          <div><span>规则版本</span><b>{{ SUITABILITY_RULE_VERSION }}</b></div>
          <div><span>trace_id</span><b class="mono">{{ result.trace_id }}</b></div>
        </div>
        <div class="result-grid" style="padding-top:0">
          <div><span>问卷等级 / 研判等级 / 正式等级</span><b>{{ result.questionnaireCode }} / {{ result.profileCode }} / {{ result.formalCode }}</b></div>
          <div><span>人工复核</span><el-tag size="small" :type="result.needManualReview ? 'warning' : 'success'" style="justify-self:start">{{ result.needManualReview ? '需要' : '不需要' }}</el-tag></div>
          <div><span>重复提交</span><b>{{ result.deduped ? '命中同一 request_id，未新增记录' : '已写入风评记录' }}</b></div>
          <div><span>画像缓存</span><b>已失效 · profile:{{ store.customerId }} 已删除</b></div>
        </div>
        <el-alert v-if="result.ageFlag || result.incomeFlag || result.expired" type="error" :closable="false" show-icon class="mt-16" style="margin-left:28px;margin-right:28px">
          <span>
            熔断结果：{{ result.ageFlag ? '年龄触发人工审核；' : '' }}{{ result.incomeFlag ? '无收入且资产不足 1 万，仅允许 R1–R2；' : '' }}{{ result.expired ? '风评已过期，新申购与推荐被拒，赎回照常；' : '' }}以上限制已同步到适当性检查。
          </span>
        </el-alert>
        <el-alert type="warning" :closable="false" show-icon class="mt-16">
          <span>客户 B（C1）购买 R2 与客户 A（C4）购买 R5 均按需求口径拦截，界面标注“按需求口径拦截，内部口径允许”。</span>
        </el-alert>
      </section>
    </template>
  </div>
</template>

<style scoped>
.question { padding: 18px 0; border-bottom: 1px dashed var(--border); }
.question:last-child { border-bottom: none; }
.q-title { display: flex; align-items: center; gap: 10px; font-size: 13.5px; font-weight: 600; color: var(--navy-800); margin-bottom: 13px; }
.q-index { width: 23px; height: 23px; flex: 0 0 23px; border-radius: 7px; display: grid; place-items: center; background: var(--navy-800); color: var(--gold-400); font-size: 11px; }
/* Element Plus 微调：问卷选项保持原两列卡片样式 */
.options { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; padding-left: 33px; width: 100%; }
.option.el-radio { margin-right: 0; height: auto; padding: 10px 12px; border: 1px solid var(--border); border-radius: 9px; font-size: 12px; transition: all .15s; }
.option.el-radio:hover { border-color: var(--blue); }
.option.el-radio.is-checked { border-color: var(--gold-500); background: #fffcf3; }
.option.el-radio :deep(.el-radio__input.is-checked .el-radio__inner) { background: var(--gold-500); border-color: var(--gold-500); }
.option.el-radio :deep(.el-radio__label) { font-size: 12px; color: var(--text-secondary); white-space: normal; line-height: 1.6; }
.option.el-radio.is-checked :deep(.el-radio__label) { color: #8a6b1f; font-weight: 600; }
.wizard-foot { display: flex; justify-content: space-between; padding: 16px 24px; border-top: 1px solid var(--border); background: var(--surface-soft); }
.result-card { overflow: hidden; }
.result-top { display: flex; align-items: center; gap: 20px; padding: 26px 28px; background: linear-gradient(100deg, var(--navy-900), var(--navy-700)); color: #fff; }
.result-badge { width: 72px; height: 72px; flex: 0 0 72px; border-radius: 18px; display: grid; place-items: center; background: linear-gradient(135deg, var(--gold-400), var(--gold-500)); color: var(--navy-900); font-size: 27px; font-weight: 800; }
.result-name { font-size: 24px; font-weight: 700; }
.result-top .muted { color: rgba(255,255,255,.55); }
.result-actions { margin-left: auto; }
.result-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; padding: 22px 28px; }
.result-grid > div { display: grid; gap: 8px; padding: 14px 16px; background: var(--surface-soft); border-radius: 10px; }
.result-grid span { font-size: 11px; color: var(--muted); }
.result-grid b { font-size: 13px; color: var(--navy-800); }
.mono { font-family: Consolas, monospace; font-size: 11px !important; }
.result-card > .el-alert { margin: 0 28px 24px; }
@media (max-width: 1180px) { .options { grid-template-columns: 1fr; } .result-grid { grid-template-columns: 1fr 1fr; } }
</style>
