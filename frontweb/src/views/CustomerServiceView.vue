<script setup>
import { ref, onMounted } from 'vue'
import {
  Headset, BookOpen, Database, BrainCircuit, PhoneCall, ShieldCheck, Wallet, Radio,
} from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import api, { USE_MOCK } from '../api/index.js'
import { store } from '../store'

const chatRef = ref(null)
const lastRoute = ref(null)
const knowledgeCollections = ref([])
const apiError = ref(null)
const routeIndex = ref(0)

// 知识集合元数据仅用于验收面板展示；条数由后端 /knowledge/list 返回，不再从 Mock 读取业务数据。
const COLLECTION_META = [
  { name: 'FAQ 知识库', code: 'fin_faq_collection', index: 'HNSW', threshold: 0.75 },
  { name: '产品知识库', code: 'fin_product_collection', index: 'IVF_FLAT', threshold: 0.7 },
  { name: '政策知识库', code: 'fin_policy_collection', index: 'IVF_FLAT', threshold: 0.7 },
]
// 意图路由验收测试集：只用后端返回的 intent / confidence / code 展示结论。
const ROUTE_CASES = [
  { text: '查询我的持仓和交易进度', threshold: 0.6 },
  { text: '基金申购后多久确认？', threshold: 0.75 },
  { text: 'XX稳健增利债券A 的风险等级和起投金额？', threshold: 0.7 },
  { text: '适当性管理要求是什么？', threshold: 0.7 },
  { text: '我想转人工客服', threshold: 0.6 },
  { text: 'asdfghjkl 无意义内容', threshold: 0.7 },
]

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

onMounted(async () => {
  if (!USE_MOCK) return
  const res = await api.knowledgeList()
  if (fail(res)) return
  const counts = {}
  for (const c of res.data?.collections || []) counts[c.name] = c.count
  knowledgeCollections.value = COLLECTION_META.map((c) => ({ ...c, count: counts[c.name] ?? 0 }))
})

// 意图路由 / 低分兜底验收：结论完全取自后端返回的 code / intent / confidence。
async function runRouteAcceptance() {
  const item = ROUTE_CASES[routeIndex.value % ROUTE_CASES.length]
  routeIndex.value += 1
  const res = await api.chat({
    agent_type: 'customer',
    session_id: crypto.randomUUID(),
    message: item.text,
    ...(USE_MOCK ? { customer_id: store.customerId, role: store.role, user_name: store.user?.name || '' } : {}),
  })
  const d = res?.data || {}
  const code = res?.code ?? 500
  fail(res) // 1002 低分兜底也属业务返回，提示后照常展示路由结果
  const conclusion = code === 200 ? '命中并执行'
    : code === 1002 ? '低分兜底'
      : code === 1001 ? '模型降级兜底'
        : `【${code}】${res?.message || CODE_TEXT[code] || '请求失败'}`
  lastRoute.value = {
    label: d.intent || '未识别',
    confidence: Number(d.confidence) || 0,
    threshold: item.threshold,
    conclusion,
    query: item.text,
    trace_id: res?.trace_id || '',
  }
}

// 知识检索验收：检索结果由后端返回，页面只做展示。
async function runKnowledgeAcceptance() {
  const res = await api.knowledgeSearch({ query: '基金申购后多久确认', collection: USE_MOCK ? 'FAQ 知识库' : 'faq', top_k: 3 })
  if (fail(res)) return
  const rows = (res.data?.results || []).map((r) => [
    r.title || r.id || '—',
    r.collection || '—',
    Number(r.score || 0).toFixed(2),
  ])
  chatRef.value?.pushAssistant([
    { type: 'text', content: '知识检索由后端返回，以下为本次检索结果：' },
    { type: 'result', title: '知识库检索结果（后端返回）', rows },
  ])
}

const initialMessages = [
  {
    id: 'cs-0', role: 'assistant', time: '14:20',
    blocks: [{ type: 'text', content: '您好，我是 XX 科技智能财富管家。我可以为您解答产品信息、申购流程、监管政策等常见问题，引用知识库时会附上来源。请问有什么可以帮您？' }],
  },
]

const suggestions = [
  '查询我的持仓和交易进度',
  '基金申购后多久确认？',
  'XX稳健增利债券A 的风险等级和起投金额？',
  '适当性管理要求是什么？',
  '我想转人工客服',
]
</script>

<template>
  <div>
    <el-alert v-if="apiError" class="mb-16" type="error" :closable="false" show-icon>
      <template #title>【{{ apiError.code }}】{{ apiError.message }}<template v-if="apiError.trace_id"> · trace_id: {{ apiError.trace_id }}</template></template>
    </el-alert>

    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">智能客服 Agent</span></template>
      <template #extra>
        <el-tag type="primary" effect="light"><ShieldCheck :size="12" style="vertical-align:-2px;margin-right:3px" />只读检索</el-tag>
        <el-tag v-if="USE_MOCK" type="info" effect="plain" style="margin-left:8px">FAQ 0.75 / 产品政策 0.70</el-tag>
      </template>
    </el-page-header>
    <div class="mb-16"><el-text type="info" size="small">RAG 检索增强 · 5 类意图路由 · 来源引用 · 低分兜底 · 跨 Agent 关注线索</el-text></div>

    <ChatWorkspace
      ref="chatRef"
      agent-name="智能客服"
      agent-subtitle="5 类意图 · 3 个知识集合 · 低分兜底"
      agent-type="customer"
      :icon="Headset"
      color="#2f6bff"
      :initial-messages="initialMessages"
      :suggestions="suggestions"
      placeholder="输入产品、政策或流程问题…"
    >
      <template #context>
        <el-card>
          <template #header><div class="row between wrap"><h3 class="row small strong"><BrainCircuit :size="15" /> 意图路由结果</h3><el-tag size="small" type="info" effect="plain">后端返回</el-tag></div></template>
          <div>
            <template v-if="lastRoute">
              <el-descriptions :column="1" border size="small"><el-descriptions-item><template #label>识别意图</template>{{ lastRoute.label }}</el-descriptions-item>
<el-descriptions-item><template #label>置信度</template>{{ lastRoute.confidence.toFixed(2) }}</el-descriptions-item>
<el-descriptions-item><template #label>验收阈值</template>{{ lastRoute.threshold }}</el-descriptions-item>
<el-descriptions-item><template #label>路由结论</template>{{ lastRoute.conclusion }}</el-descriptions-item></el-descriptions>
              <div class="tiny muted mt-12 mono">trace_id: {{ lastRoute.trace_id }}</div>
            </template>
            <div v-else class="tiny muted">运行下方验收按钮后，在此展示后端返回的意图路由与置信度。</div>
            <el-button class="mt-12" size="small" style="width:100%" @click="runRouteAcceptance">
              <Radio :size="13" style="margin-right:3px" />运行意图路由验收
            </el-button>
          </div>
        </el-card>

        <el-card v-if="USE_MOCK">
          <template #header><div class="row between wrap"><h3 class="row small strong"><Database :size="15" /> 知识库状态</h3><el-tag size="small" type="success">正常</el-tag></div></template>
          <div>
            <div v-for="k in knowledgeCollections" :key="k.code" style="padding:9px 0;border-bottom:1px dashed var(--border)">
              <div class="row between"><span class="strong small">{{ k.name }}</span><el-tag size="small" type="info" effect="plain">{{ k.count }} 条</el-tag></div>
              <div class="row between tiny muted mt-8"><span>{{ k.code }}</span><span>{{ k.index }} · ≥{{ k.threshold }}</span></div>
            </div>
            <el-alert class="mt-12" type="info" :closable="false" show-icon title="标签置信度四档：风评问卷 0.9 / AI 对话提取 0.6 / 用户自述 0.4 / 默认 0.2。" />
            <el-button class="mt-12" size="small" style="width:100%" @click="runKnowledgeAcceptance">
              <BookOpen :size="13" style="margin-right:3px" />运行知识检索验收
            </el-button>
          </div>
        </el-card>

        <el-card v-if="store.role === 'customer'">
          <template #header><div class="row between wrap"><h3 class="row small strong"><Wallet :size="15" /> 本人业务（只读）</h3><el-tag size="small" type="success">Token 身份</el-tag></div></template>
          <div>
            <el-descriptions :column="1" border size="small"><el-descriptions-item><template #label>可见范围</template>仅本人持仓与进度</el-descriptions-item>
<el-descriptions-item><template #label>办理权限</template>无（办理走员工）</el-descriptions-item></el-descriptions>
            <el-alert class="mt-12" type="info" :closable="false" show-icon title="身份取自登录 Token，请求体中的 customer_id 不决定归属。" />
          </div>
        </el-card>

        <el-card v-if="USE_MOCK">
          <template #header><div class="row between wrap"><h3 class="row small strong"><Radio :size="15" /> 跨 Agent 关注线索</h3><el-tag size="small" type="info" effect="plain">FR-803</el-tag></div></template>
          <div class="small">
            <el-timeline style="padding-left:2px;margin-top:4px">
              <el-timeline-item
                v-for="i in ['product_inquiry 产品咨询', 'policy_explain 政策解读', 'faq 常见问题', 'chitchat 闲聊', 'transfer_human 转人工']"
                :key="i"
                color="#c9a84c"
                size="small"
              ><span class="small" style="color:var(--text-secondary)">{{ i }}</span></el-timeline-item>
            </el-timeline>
            <el-alert class="mt-12" type="info" :closable="false" title="同一会话第 3 次询问转账限额 / 拆分转账 / 规避大额报告，才发布 suspicious_intent；第 2 次不生成。" />
          </div>
        </el-card>

        <el-button v-if="USE_MOCK" style="width:100%" @click="store.notify('已生成人工转接单（模拟）')">
          <PhoneCall :size="14" style="margin-right:4px" />生成人工转接单
        </el-button>
      </template>
    </ChatWorkspace>
  </div>
</template>
