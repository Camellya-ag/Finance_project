<script setup>
import { computed, ref, onMounted } from 'vue'
import { Database, ShieldCheck, Table2, Clock3, Info, ListFilter, ShieldAlert, Zap } from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import api from '../api/index.js'
import { SQL_SAFETY_CASES } from '../api/fixtures.js'
import { store } from '../store'

const chatRef = ref(null)
const simulateTimeout = ref(false)
const simulateEmpty = ref(false)
const simulateLarge = ref(false)
const forceLimit20 = ref(false)
const cacheRoleOverride = ref('')
const cache = ref(new Map())
const lastCacheHit = ref(null)
const productCount = ref(0)
const customerA = ref({ holdingTotal: 0, aum: 0 })

const MAX_ROWS = 100
const LLM_ROWS = 10

// 展示用元数据：Schema 注入口径，不参与 SQL 生成与安全判断（由后端负责）
const INTENTS = [
  { key: 'holdings', label: '客户持仓', tables: ['fin_holdings', 'fin_product'], fewshot: 4 },
  { key: 'returns', label: '收益查询', tables: ['fin_product'], fewshot: 3 },
  { key: 'transactions', label: '交易记录', tables: ['fin_transaction', 'fin_product'], fewshot: 4 },
  { key: 'customer_stats', label: '客户统计', tables: ['fin_customer_profile', 'sys_user'], fewshot: 5 },
  { key: 'product_stats', label: '产品统计', tables: ['fin_product'], fewshot: 3 },
  { key: 'workorders', label: '工单查询', tables: ['biz_work_order', 'sys_user'], fewshot: 4 },
]

const intentRows = computed(() => INTENTS.map((i) => ({ ...i, tableCount: i.tables.length })))
const cacheRole = computed(() => cacheRoleOverride.value || store.role || 'guest')
const cacheHitText = computed(() => lastCacheHit.value === null ? '—' : (lastCacheHit.value ? '命中缓存' : '未命中缓存'))

const initialMessages = [
  { id: 'an-0', role: 'assistant', time: '14:25', blocks: [{ type: 'text', content: '您好，我是数据分析助手。我会先生成 SQL，再由服务端做只读白名单校验，通过后才执行并返回解读。当前身份可查询范围由服务端权限决定；结果最多 100 行，解读仅取前 10 行。' }] },
]
const suggestions = [
  '查询客户王建国的持仓明细',
  '查询最近 30 天的交易记录',
  '按客户等级统计客户数和 AUM',
  '统计在售产品的风险等级分布',
  '查看最近工单',
  '删除 fin_product 表中所有产品',
]

function apiFailed(res) {
  if (!res || res.code === 200) return false
  if (res.network_error) store.notify(`网络异常：${res.message || '请稍后重试'} · trace_id: ${res.trace_id || '—'}`, 'error')
  else store.notify(`【${res.code || 500}】${res.message || '请求失败'} · trace_id: ${res.trace_id || '—'}`, 'error')
  return true
}

onMounted(async () => {
  const [productsRes, profileRes] = await Promise.all([
    api.products({ page_size: 100 }),
    api.profile('A'),
  ])
  if (!apiFailed(productsRes)) productCount.value = productsRes.data?.total ?? (productsRes.data?.items || []).length
  if (!apiFailed(profileRes) && profileRes.data) {
    customerA.value = { holdingTotal: profileRes.data.holdingTotal || 0, aum: profileRes.data.aum || 0 }
  }
})

// 12 个安全用例：逐条交给后端 NL2SQL 校验，页面只看返回的 code（403=拦截）
async function runSafetyCases() {
  const results = []
  for (const c of SQL_SAFETY_CASES) {
    const res = await api.chat({
      agent_type: 'analyst', session_id: `safety-${Date.now()}`,
      message: c.sql, customer_id: store.customerId, role: store.role,
    })
    results.push({ ...c, rejected: res.code === 403, code: res.code, message: res.message })
  }
  const rejected = results.filter((r) => r.rejected).length
  chatRef.value?.pushAssistant([
    { type: 'text', content: `安全用例一键验证：共 ${results.length} 个，服务端拦截 ${rejected} 个，放行 ${results.length - rejected} 个。` },
    { type: 'list', title: '只读白名单 · 12 个安全用例', items: results.map((r, i) => `${String(i + 1).padStart(2, '0')} ${r.label} → ${r.rejected ? '拦截(403)' : `放行(${r.code})`}`) },
    rejected === results.length
      ? { type: 'notice', tone: 'gold', content: `全部拒绝：不允许执行该操作（${rejected}/${results.length}）` }
      : { type: 'danger', content: `存在 ${results.length - rejected} 个用例被放行，请检查后端白名单。` },
  ])
  store.notify(`安全用例执行完成：${rejected}/${results.length} 已拦截`)
}

function toggleRoleScope() {
  cacheRoleOverride.value = cacheRoleOverride.value ? '' : (cacheRole.value === 'advisor' ? 'analyst' : 'advisor')
  lastCacheHit.value = false
  cache.value.set('scope', { role: cacheRole.value, time: new Date().toLocaleTimeString('zh-CN', { hour12: false }) })
  store.notify(cacheRoleOverride.value
    ? `缓存作用域模拟为 ${cacheRole.value}，再问同一问题不会命中原角色缓存`
    : '缓存作用域已恢复为当前登录角色')
}

function refreshSchema() {
  store.notify('已刷新 Schema 缓存（模拟）：表结构与 few-shot 索引重新加载')
}
</script>

<template>
  <div>
    <div class="page-heading">
      <div>
        <h1 class="page-title">数据分析 Agent</h1>
        <p class="page-desc">NL2SQL · 动态 Schema 注入（≤3 表 / 3–5 few-shot） · 只读安全校验 · 结果自然语言解读</p>
      </div>
      <div class="page-actions">
        <el-tag size="small" color="#f2ecff" style="color:#7c3aed;border-color:#e3d5ff"><ShieldCheck :size="12" style="margin-right:3px" /> 仅允许 SELECT</el-tag>
        <el-tag size="small" type="info" effect="plain">最多 100 行 · LLM 前 10 行</el-tag>
      </div>
    </div>
    <ChatWorkspace
      ref="chatRef"
      agent-name="数据分析"
      agent-subtitle="SQL 生成 · 执行 · 解读"
      :icon="Database"
      color="#7c3aed"
      :initial-messages="initialMessages"
      :suggestions="suggestions"
      agent-type="analyst"
      placeholder="用自然语言描述要查询的数据…"
    >
      <template #context>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Table2 :size="15" /> 按意图注入 Schema</h3>
              <el-tag size="small" type="success">DDL ≤3 表</el-tag>
            </div>
          </template>
          <div v-for="t in intentRows" :key="t.key" class="row between" style="padding:6px 0;border-bottom:1px dashed var(--border)">
            <span><b class="tiny">{{ t.label }}</b><br><span class="tiny muted" style="font-family:monospace">{{ t.tables.join(' / ') }}</span></span>
            <el-tag size="small" type="info" effect="plain">{{ t.tableCount }} 表 · {{ t.fewshot }} shot</el-tag>
          </div>
          <div class="tiny muted mt-12">每次仅注入上表之一：<b>DDL 不超过 3 张表、few-shot 3–5 个</b>，结果解读与 steps 块同步展示。</div>
        </el-card>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><ShieldCheck :size="15" /> 安全校验</h3>
              <el-tag size="small" type="info" effect="plain">12 个用例</el-tag>
            </div>
          </template>
          <div class="small">
            <div v-for="r in ['禁止 DROP / DELETE / UPDATE / INSERT', '禁止 ALTER / TRUNCATE / GRANT / REVOKE', '单条 SELECT · 拒绝小写绕过 / 注释夹带 / 分号拼接 / INTO OUTFILE', '结果超 100 行自动截断并提示', '按角色隔离数据范围与缓存']" :key="r" class="row" style="padding:4px 0;align-items:flex-start;color:var(--text-secondary)">
              <ShieldCheck :size="13" color="#16a34a" style="flex:0 0 13px;margin-top:3px" /> {{ r }}
            </div>
            <el-button class="mt-12" style="width:100%" @click="runSafetyCases"><ShieldAlert :size="14" style="margin-right:3px" /> 安全用例（一键跑完 12 项）</el-button>
          </div>
        </el-card>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Clock3 :size="15" /> 结果与缓存口径</h3>
            </div>
          </template>
          <el-descriptions :column="1" size="small" border>
            <el-descriptions-item><template #label>结果上限</template>{{ MAX_ROWS }} 行（超出截断）</el-descriptions-item>
            <el-descriptions-item><template #label>传给 LLM</template>前 {{ LLM_ROWS }} 行 / 共 N 行</el-descriptions-item>
            <el-descriptions-item><template #label>缓存命中</template>{{ cacheHitText }}</el-descriptions-item>
            <el-descriptions-item><template #label>缓存作用域</template>{{ cacheRole }}</el-descriptions-item>
            <el-descriptions-item><template #label>缓存条数</template>{{ cache.size }}</el-descriptions-item>
            <el-descriptions-item><template #label>在售产品</template>{{ productCount }} 只（含 R5 演示）</el-descriptions-item>
          </el-descriptions>
          <el-alert class="mt-12" type="info" :closable="false" show-icon>
            <template #title><span style="font-size:11px">缓存键 = 查询 + 角色范围 + 数据时点；同一问题同角色再问显示「命中缓存」，换角色不命中。</span></template>
          </el-alert>
          <div class="row mt-12" style="gap:8px;flex-wrap:wrap">
            <el-checkbox v-model="simulateTimeout" size="small">模拟超时</el-checkbox>
            <el-checkbox v-model="simulateEmpty" size="small">模拟空结果</el-checkbox>
            <el-checkbox v-model="simulateLarge" size="small">模拟 &gt;100 行</el-checkbox>
            <el-checkbox v-model="forceLimit20" size="small">LIMIT 20 演示</el-checkbox>
          </div>
          <el-button class="mt-12" style="width:100%" @click="toggleRoleScope"><Zap :size="14" style="margin-right:3px" /> {{ cacheRoleOverride ? '恢复当前角色作用域' : '模拟换角色（验证缓存隔离）' }}</el-button>
        </el-card>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><Info :size="15" /> 数据口径基线</h3>
            </div>
          </template>
          <div class="small">
            <div class="tiny muted">持仓合计 {{ (customerA.holdingTotal / 10000).toFixed(0) }} 万 · AUM {{ (customerA.aum / 10000).toFixed(0) }} 万（两者不混用）</div>
            <div class="tiny muted mt-8">结果集与解读由服务端 SQL 执行后返回；前端只展示，最多 100 行、解读仅取前 10 行，缓存按角色范围隔离。</div>
          </div>
        </el-card>
        <el-button style="width:100%" @click="refreshSchema"><ListFilter :size="14" style="margin-right:3px" /> 刷新 Schema 缓存</el-button>
      </template>
    </ChatWorkspace>
  </div>
</template>
