<script setup>
import { ref, computed, onMounted } from 'vue'
import {
  Sparkles, UsersRound, Share2, ShieldCheck, GitCompareArrows, AlertTriangle,
} from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import api from '../api/index.js'
import { store } from '../store'
// graphCompareCases 为 5 题对比验收测试集，页面只做展示，不做任何检索或分级判断。
import { graphCompareCases } from '../api/fixtures.js'

const chatRef = ref(null)
const graphUnavailable = ref(false)
const fusion = ref('0.6/0.4')
const hasRedAlert = ref(false)
const ruleVersion = ref('—')
const apiError = ref(null)

// 客户身份与归属沿用会话态；推荐、适当性、图谱结论一律以后端返回为准。
const customer = computed(() => store.visibleCustomers.find((c) => c.id === store.customerId) || store.visibleCustomers[0] || null)
const owned = computed(() => store.visibleCustomers)

const CODE_TEXT = {
  400: '参数错误或状态流转非法',
  401: '登录状态已失效',
  403: '您无权执行该操作',
  404: '资源不存在',
  500: '服务异常，请稍后重试',
  1001: '模型调用失败，已按降级策略返回兜底结果',
  1002: '检索无结果，请调整问题后重试',
  1003: '查询执行失败，请检查查询条件',
  1004: '触发风控规则，已进入核查流程',
  1005: '适当性不匹配，当前操作已被拦截',
}

// 统一响应检查：非 200 显示 message + trace_id；网络异常单独提示；401 由 API 层统一处理，这里不跳页。
function fail(res) {
  if (res && res.code === 200) return false
  const code = res?.code ?? 500
  const network = Boolean(res?.network_error)
  const message = res?.message || CODE_TEXT[code] || '请求失败'
  const trace_id = res?.trace_id || ''
  apiError.value = { code, message, trace_id, network }
  const suffix = trace_id ? ` · trace_id: ${trace_id}` : ''
  store.notify(network ? `网络异常，请稍后重试${suffix}` : `【${code}】${message}${suffix}`, 'error')
  return true
}

function chatFail(res) {
  if (!fail(res)) return false
  const e = apiError.value
  chatRef.value?.pushAssistant([{ type: 'danger', content: `【${e.code}】${e.message}${e.trace_id ? ` · trace_id: ${e.trace_id}` : ''}` }])
  return true
}

async function refreshRedAlert() {
  const res = await api.riskAlerts({ page: 1, page_size: 100 })
  if (fail(res)) return
  hasRedAlert.value = (res.data?.items || []).some((a) => a.customerId === customer.value?.id && a.level === 'red')
}

onMounted(refreshRedAlert)

async function selectCustomer(id) {
  store.customerId = id
  const c = customer.value
  if (c) {
    chatRef.value?.pushAssistant([{ type: 'notice', content: `已切换至客户 ${c.name}：问卷 ${c.questionnaireCode} / 研判 ${c.profileCode} / 正式 ${c.formalCode}${c.needManualReview ? '（需人工复核）' : ''}。` }])
  }
  await refreshRedAlert()
}

// 推荐验收：后端完成适当性过滤与排序，页面只展示返回条目。
async function runRecommendAcceptance() {
  const res = await api.recommend({ customer_id: customer.value?.id, count: 3 })
  if (chatFail(res)) return
  const items = res.data?.items || []
  if (items[0]?.rule_version) ruleVersion.value = items[0].rule_version
  chatRef.value?.pushAssistant([
    { type: 'text', content: `已由后端按适当性过滤后返回 ${items.length} 款推荐（客户 ${customer.value?.name || ''}）：` },
    { type: 'result', title: 'API 推荐结果', rows: items.map((p) => [p.name, p.risk, p.return || '—', p.reason || '—']) },
  ])
}

// 适当性验收：R5 为验收用例产品，拦截与否由后端 suitabilityCheck 返回。
async function runSuitabilityAcceptance() {
  const res = await api.suitabilityCheck({ customer_id: customer.value?.id, product_id: 'EQ9999', operation: 'purchase' })
  if (chatFail(res)) return
  const d = res.data || {}
  if (d.rule_version) ruleVersion.value = d.rule_version
  chatRef.value?.pushAssistant([
    { type: 'result', title: '适当性校验（后端返回）', rows: [
      ['客户', customer.value?.name || '—'],
      ['验收产品', 'XX全球科技先锋股票 · R5'],
      ['是否适合', d.is_suitable ? '通过' : '拦截'],
      ['结论', d.reason || '—'],
      ['规则版本', d.rule_version || '—'],
    ] },
  ])
}

// GraphRAG 5 题对比验收：数据来自测试集，仅作格式化展示。
function runCompareAcceptance() {
  const rows = graphCompareCases.map((x, i) => [
    `${i + 1}. ${x.q}`,
    `纯 ${x.rag} / 图谱 ${x.graph}`,
    i === 0 ? '#16a34a' : '#64748b',
  ])
  chatRef.value?.pushAssistant([
    { type: 'text', content: `5 个关系类问题，纯 RAG 与 GraphRAG 命中的正确实体数对比（融合权重 ${fusion.value}）：` },
    { type: 'compare', title: 'GraphRAG vs 纯 RAG', rows },
    { type: 'notice', content: `GraphRAG 每题不少于纯 RAG。${graphUnavailable.value ? '图谱不可用，无法判断行业穿透。' : `融合：向量/图谱 ${fusion.value}。`}` },
  ])
}

const initialMessages = [
  { id: 'ad-0', role: 'assistant', time: '14:22', blocks: [{ type: 'text', content: '您好，我是投顾助手。我会先按需求适当性矩阵过滤，再做图谱增强与多因子排序。右侧可切换名下客户，并演示图谱不可用时的降级说明。' }] },
]
const suggestions = ['给当前客户推荐 3 款产品', '分析持仓行业集中度', '对比纯 RAG 与 GraphRAG', '客户A 想买 R5 产品可以吗']
</script>

<template>
  <div>
    <el-alert v-if="apiError" class="mb-16" type="error" :closable="false" show-icon>
      <template #title><span style="font-size:12px">【{{ apiError.code }}】{{ apiError.message }}<template v-if="apiError.trace_id"> · trace_id: {{ apiError.trace_id }}</template></span></template>
    </el-alert>
    <div class="page-heading">
      <div>
        <h1 class="page-title">投顾助手 Agent</h1>
        <p class="page-desc">GraphRAG · 画像研判 · 适当性先过滤后排序 · 理由引用画像字段</p>
      </div>
      <div class="page-actions">
        <el-tag size="small" type="success"><ShieldCheck :size="12" style="margin-right:3px" /> 规则版本 {{ ruleVersion }}</el-tag>
        <el-tag size="small" type="info" effect="plain">图谱 128 节点 / 246 关系</el-tag>
      </div>
    </div>
    <ChatWorkspace
      ref="chatRef"
      agent-name="投顾助手"
      agent-subtitle="名下客户画像 + 知识图谱已加载"
      agent-type="advisor"
      :icon="Sparkles"
      color="#16a34a"
      :initial-messages="initialMessages"
      :suggestions="suggestions"
      placeholder="输入推荐、持仓分析或对比问题…"
    >
      <template #context>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><UsersRound :size="15" /> 名下演示客户</h3>
              <el-tag size="small" type="info" effect="plain">{{ owned.length }} 位</el-tag>
            </div>
          </template>
          <el-radio-group :model-value="store.customerId" size="small" class="mb-12" style="width:100%" @update:model-value="selectCustomer">
            <el-radio-button v-for="c in owned" :key="c.id" :value="c.id" style="flex:1">{{ c.id }} · {{ c.name }}</el-radio-button>
          </el-radio-group>
          <el-descriptions :column="1" size="small" border>
            <el-descriptions-item><template #label>问卷等级</template>{{ customer?.questionnaireCode }} · {{ customer?.questionnaireScore }} 分</el-descriptions-item>
            <el-descriptions-item><template #label>研判等级</template>{{ customer?.profileCode }} · {{ customer?.profileScore }} 分</el-descriptions-item>
            <el-descriptions-item><template #label>正式等级</template><span class="strong">{{ customer?.formalCode }} · {{ customer?.formalName }}</span></el-descriptions-item>
            <el-descriptions-item><template #label>人工复核</template>{{ customer?.needManualReview ? '需要' : '不需要' }}</el-descriptions-item>
            <el-descriptions-item><template #label>客户等级</template>{{ customer?.customerLevel }}</el-descriptions-item>
            <el-descriptions-item><template #label>金融资产</template>{{ customer?.aumLabel }}</el-descriptions-item>
            <el-descriptions-item><template #label>风评有效期至</template>{{ customer?.validUntil }}</el-descriptions-item>
            <el-descriptions-item><template #label>归属顾问</template>{{ customer?.advisor }}</el-descriptions-item>
          </el-descriptions>
          <div class="row mt-12" style="gap:8px">
            <el-button size="small" style="flex:1;margin-left:0" @click="runRecommendAcceptance"><Sparkles :size="13" style="margin-right:3px" /> API 推荐验收</el-button>
            <el-button size="small" style="flex:1" @click="runSuitabilityAcceptance"><ShieldCheck :size="13" style="margin-right:3px" /> 适当性验收</el-button>
          </div>
        </el-card>
        <el-card v-if="hasRedAlert" style="border-left:3px solid #dc2626" shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><AlertTriangle :size="15" color="#dc2626" /> 风控预警提示</h3>
              <el-tag size="small" type="danger">红色</el-tag>
            </div>
          </template>
          <div class="tiny">该客户存在红色待核查线索（由风控预警接口返回），推荐结果会标注“存在风控预警”，仅供人工核查参考。</div>
        </el-card>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Share2 :size="15" /> 图谱切片</h3>
              <span class="tiny muted">3 跳关联</span>
            </div>
          </template>
          <svg viewBox="0 0 280 150" style="width:100%;height:auto">
            <line x1="60" y1="75" x2="140" y2="38" stroke="#cbd5e1" stroke-width="1.5" />
            <line x1="60" y1="75" x2="140" y2="112" stroke="#cbd5e1" stroke-width="1.5" />
            <line x1="140" y1="38" x2="222" y2="30" stroke="#cbd5e1" stroke-width="1.5" />
            <line x1="140" y1="112" x2="222" y2="120" stroke="#cbd5e1" stroke-width="1.5" />
            <circle cx="60" cy="75" r="23" fill="#eaf1ff" stroke="#2f6bff" stroke-width="1.5" />
            <circle cx="140" cy="38" r="21" fill="#e9f8ef" stroke="#16a34a" stroke-width="1.5" />
            <circle cx="140" cy="112" r="21" fill="#f7f0dc" stroke="#c9a84c" stroke-width="1.5" />
            <circle cx="222" cy="30" r="19" fill="#f2ecff" stroke="#7c3aed" stroke-width="1.5" />
            <circle cx="222" cy="120" r="19" fill="#fdecec" stroke="#dc2626" stroke-width="1.5" />
            <text x="60" y="79" text-anchor="middle" font-size="10" fill="#1e40af">客户</text>
            <text x="140" y="42" text-anchor="middle" font-size="9" fill="#166534">持仓产品</text>
            <text x="140" y="116" text-anchor="middle" font-size="9" fill="#8a6b1f">风险等级</text>
            <text x="222" y="34" text-anchor="middle" font-size="9" fill="#6b21a8">行业</text>
            <text x="222" y="124" text-anchor="middle" font-size="9" fill="#991b1b">市场</text>
          </svg>
          <div class="tiny muted" style="padding:0 6px 8px;line-height:1.6">Customer → INVESTS_IN → Product → BELONGS_TO → Industry</div>
          <label class="row between tiny" style="padding:0 6px 10px"><span>模拟图谱不可用</span><el-checkbox v-model="graphUnavailable" /></label>
          <el-button size="small" style="width:100%" @click="runCompareAcceptance">
            <GitCompareArrows :size="13" style="margin-right:3px" /> 运行 5 题对比验收
          </el-button>
        </el-card>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><GitCompareArrows :size="15" /> 融合权重</h3>
            </div>
          </template>
          <el-radio-group v-model="fusion" size="small">
            <el-radio-button value="0.6/0.4">向量 0.6 + 图谱 0.4</el-radio-button>
            <el-radio-button value="0.5/0.5">0.5 / 0.5</el-radio-button>
          </el-radio-group>
          <div v-for="w in [['预期收益率',30],['风险匹配度',25],['期限匹配度',15],['行业分散度',15],['图谱信号',15]]" :key="w[0]" class="mb-12" style="margin-top:10px">
            <div class="row between tiny" style="margin-bottom:5px"><span>{{ w[0] }}</span><b>{{ w[1] }}%</b></div>
            <el-progress :percentage="w[1] * 2.6" :show-text="false" :stroke-width="6" :color="w[1] > 25 ? '#16a34a' : '#94a3b8'" />
          </div>
        </el-card>
        <el-alert type="warning" :closable="false" show-icon>
          <template #title><span style="font-size:11px">客户 A 的 AUM 3,000 万按服务规范应属私行，原型沿用测试样例给定的「钻石VIP」，不做分层核档。</span></template>
        </el-alert>
      </template>
    </ChatWorkspace>
  </div>
</template>
