<script setup>
import { ref, computed } from 'vue'
import { Sparkles, UsersRound, ShieldCheck, KeyRound } from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import { store } from '../store'

// 投顾 Agent（FR-405 至 FR-408）：4 类意图 —— 产品推荐、持仓分析、资产配置、对比分析。
// 页面只做展示：适当性过滤、排序、图谱检索、对象级授权全部在后端完成。
const chatRef = ref(null)

// 员工代客户咨询：customer_id 传参走对象级授权（顾问只能问名下客户，越权服务端返回 403）。
// 本机种子数据（backend/scripts/seed_data.py）：快捷选项只减少手输，服务端仍逐个校验归属。
const customerInput = ref(null)
const demoCustomers = [
  { id: 1189, name: '张晓明', advisor: 'advisor_li' },
  { id: 1190, name: '王建国（样例）', advisor: 'advisor_li' },
  { id: 1191, name: '陈秀兰（样例）', advisor: 'advisor_zhou' },
  { id: 1192, name: '李伟', advisor: 'advisor_zhou' },
  { id: 1193, name: '赵鹏', advisor: 'advisor_li' },
  { id: 1194, name: '王建国（客户A）', advisor: 'advisor_zhou' },
  { id: 1195, name: '陈秀兰（客户B）', advisor: 'advisor_li' },
]
const customerId = computed(() => {
  const v = customerInput.value
  if (v === '' || v == null) return null
  const n = Number(v)
  return Number.isInteger(n) && n >= 1 ? n : null
})

const intents = [
  ['产品推荐', 'product.recommend', '适当性先过滤后排序，理由引用画像字段'],
  ['持仓分析', 'graph.view', 'MySQL 持仓 + 图谱行业分布与市场穿透'],
  ['资产配置', 'product.recommend', '按画像风险等级对比当前持仓类型占比'],
  ['对比分析', 'graph.view', 'GraphRAG 多跳查询与向量融合排序'],
]

// SSE 错误只提示一次：同一次请求产生的 error 事件只 notify 一回（聊天气泡里另有详文）。
let lastErrorKey = ''
function onStreamError(err) {
  const key = `${err.code}:${err.message}:${err.trace_id}`
  if (key === lastErrorKey) return
  lastErrorKey = key
  setTimeout(() => { lastErrorKey = '' }, 3000)
  store.notify(`【${err.code}】${err.message}${err.trace_id ? ` · trace_id: ${err.trace_id}` : ''}`, 'error')
}

const initialMessages = [
  {
    id: 'ad-0', role: 'assistant', time: '14:22',
    blocks: [{ type: 'text', content: '您好，我是投顾助手。请先在右侧输入要咨询的客户编号（仅限您名下客户），然后提出产品推荐、持仓分析、资产配置或对比分析问题。推荐与适当性判断全部由服务端完成。' }],
  },
]
const suggestions = [
  '该客户适合推荐什么产品？',
  '帮我分析一下该客户的持仓',
  '该客户的资产配置比例怎么建议？',
  '该客户和另一位客户有什么共同持仓？',
]
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">投顾助手 Agent</span></template>
      <template #extra>
        <el-tag size="small" type="success" effect="light"><ShieldCheck :size="12" style="vertical-align:-2px;margin-right:3px" />适当性先过滤后排序</el-tag>
        <el-tag size="small" type="info" effect="plain" style="margin-left:8px">GraphRAG</el-tag>
      </template>
    </el-page-header>
    <div class="mb-16"><el-text type="info" size="small">4 类意图 · 员工代客户咨询 · 对象级授权（名下客户） · 风控预警提示 · 图谱降级说明</el-text></div>

    <ChatWorkspace
      ref="chatRef"
      agent-name="投顾助手"
      agent-subtitle="推荐 · 持仓 · 配置 · 对比"
      agent-type="advisor"
      :customer-id="customerId"
      :icon="Sparkles"
      color="#16a34a"
      :initial-messages="initialMessages"
      :suggestions="suggestions"
      placeholder="输入推荐、持仓分析、资产配置或对比问题…"
      @stream-error="onStreamError"
    >
      <template #context>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><KeyRound :size="15" /> 咨询客户</h3>
              <el-tag size="small" type="info" effect="plain">员工代客户咨询</el-tag>
            </div>
          </template>
          <el-select
            v-model="customerInput"
            filterable
            allow-create
            clearable
            placeholder="输入或选择客户编号"
            style="width:100%"
          >
            <el-option v-for="c in demoCustomers" :key="c.id" :value="c.id" :label="`${c.id} · ${c.name}`">
              <span>{{ c.id }} · {{ c.name }}</span>
              <span class="tiny muted" style="float:right">{{ c.advisor }}</span>
            </el-option>
          </el-select>
          <el-alert
            v-if="!customerId"
            class="mt-12"
            type="info"
            :closable="false"
            show-icon
            title="未指定客户：问题中点名客户也可识别；客户角色身份取自 Token。"
          />
          <el-alert
            v-else
            class="mt-12"
            type="success"
            :closable="false"
            show-icon
            :title="`当前以客户编号 ${customerId} 发起咨询，服务端校验归属，非名下客户返回 403。`"
          />
          <div class="tiny muted mt-12">客户编号为 sys_user 自增 ID（重新播种会变）；下拉项仅为本机当前种子数据的快捷输入，也可直接键入任意编号。归属校验在服务端，投顾只能咨询名下客户。</div>
        </el-card>

        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><UsersRound :size="15" /> 4 类意图与权限</h3>
            </div>
          </template>
          <div v-for="it in intents" :key="it[0]" style="padding:7px 0;border-bottom:1px dashed var(--border)">
            <div class="row between"><span class="strong small">{{ it[0] }}</span><el-tag size="small" type="info" effect="plain" class="mono">{{ it[1] }}</el-tag></div>
            <div class="tiny muted mt-8" style="margin-top:3px">{{ it[2] }}</div>
          </div>
          <el-alert class="mt-12" type="warning" :closable="false" show-icon>
            <template #title><span style="font-size:11px">投顾能力上限为只读：不能下单、不能改联系方式。风评过期或缺失时不生成推荐（1005），原因如实展示。</span></template>
          </el-alert>
        </el-card>
      </template>
    </ChatWorkspace>
  </div>
</template>
