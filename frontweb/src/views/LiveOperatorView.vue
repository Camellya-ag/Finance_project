<script setup>
import { ref, computed } from 'vue'
import { ArrowLeftRight, ShieldCheck, ClipboardCheck, TimerReset, KeyRound } from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import CustomerSelect from '../components/CustomerSelect.vue'
import { store } from '../store'
import { buildFaqGroups } from '../data/agentFaq'

// 业务操作 Agent（FR-501 至 FR-507 + OQ-49 工单查询）：9 类意图，全部写操作由后端子图完成参数抽取、
// 授权、适当性与二次确认；页面只展示状态化结果（追问 / 候选 / 确认卡片 / 结果 / 拒绝）。
const chatRef = ref(null)

// 代办客户选择：与客服/投顾同一交互。选中后 customer_id 随请求发出，
// 后端 resolve_customer 在抽取不到客户姓名时回落到前端选定的客户（nodes.py）。
// 也可以在问题里直接点名客户（走姓名消歧），两种方式并存。
const customerInput = ref(null)
const customerId = computed(() => {
  const v = customerInput.value
  if (v === '' || v == null) return null
  const n = Number(v)
  return Number.isInteger(n) && n >= 1 ? n : null
})

const intents = [
  ['申购', '理财顾问（名下客户）', '金额 > 1 万元需二次确认'],
  ['赎回', '理财顾问（名下客户）', '份额 > 1 万份需二次确认'],
  ['转账', '客户经理（名下客户）', '金额 > 5 万元需二次确认'],
  ['信息更新', '客户经理（名下客户）', '改联系信息，留痕工单自动关闭'],
  ['风评重做', '理财顾问（名下客户）', '生成工单，风评由客户或顾问重新提交'],
  ['产品查询', '理财顾问', '只读，不产生流水'],
  ['可疑上报', '风控专员', '需指明预警编号，风控模块上线后办理'],
  ['工单创建', '客户经理（名下客户）', '手工仅支持投诉建议'],
  ['工单查询', '员工（范围按工单服务）', '只读：待办与进度查询'],
]

// OQ-42：欢迎语在空会话时与示例问题一起展示（不再作为预置消息）
const welcome = '您好，我是业务操作助手。支持申购、赎回、转账、信息更新、风评重做、产品查询、可疑上报、工单创建与工单查询 9 类意图。写操作会经过参数抽取、归属与权限校验、适当性检查和必要的二次确认，全部由服务端完成。'
// 常见问题按角色动态生成（src/data/agentFaq.js）：理财顾问有申购/赎回/风评重做/产品查询，
// 客户经理有转账/信息更新/投诉工单，风控专员只有工单查询/可疑上报；越权测试组随角色适配。
// 代办话术统一"当前咨询客户"口径，先在这里选好客户再点示例问题即可闭环。
const questionGroups = computed(() => buildFaqGroups('operator', store.role))
const suggestions = computed(() => questionGroups.value
  .filter((g) => g.tone !== 'danger')
  .flatMap((g) => g.questions)
  .slice(0, 5))

// SSE 错误只提示一次：同一次请求产生的 error 事件只 notify 一回（聊天气泡里另有详文）。
let lastErrorKey = ''
function onStreamError(err) {
  const key = `${err.code}:${err.message}:${err.trace_id}`
  if (key === lastErrorKey) return
  lastErrorKey = key
  setTimeout(() => { lastErrorKey = '' }, 3000)
  store.notify(`【${err.code}】${err.message}${err.trace_id ? ` · trace_id: ${err.trace_id}` : ''}`, 'error')
}

// "取消"只作废本地卡片：服务端令牌留在 Redis 里自然过期（没有取消接口），不下发任何业务变更。
function onDecline() {
  chatRef.value?.pushAssistant([{ type: 'text', content: '操作已取消，未产生任何流水或工单。如需办理请重新发起。' }])
  store.notify('操作已取消', 'info')
}
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">业务操作 Agent</span></template>
      <template #extra>
        <el-tag size="small" type="warning" effect="light"><ShieldCheck :size="12" style="vertical-align:-2px;margin-right:3px" />大额操作二次确认</el-tag>
        <el-tag size="small" type="info" effect="plain" style="margin-left:8px">NL2API</el-tag>
      </template>
    </el-page-header>
    <div class="mb-16"><el-text type="info" size="small">9 类意图 · 归属与权限服务端判定 · 同名消歧 · 二次确认 5 分钟有效</el-text></div>

    <ChatWorkspace
      ref="chatRef"
      agent-name="业务操作"
      agent-subtitle="权限校验 · 客户消歧 · 二次确认 · 审计留痕"
      agent-type="operator"
      :customer-id="customerId"
      :icon="ArrowLeftRight"
      color="#e08a0b"
      :welcome="welcome"
      :suggestions="suggestions"
      :question-groups="questionGroups"
      placeholder="用一句话描述要办理的业务…"
      @stream-error="onStreamError"
      @decline="onDecline"
    >
      <template #context>
        <el-card shadow="never">
          <template #header>
            <div class="row between" style="gap:12px;flex-wrap:wrap">
              <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><KeyRound :size="15" /> 代办客户</h3>
              <el-tag size="small" type="info" effect="plain">员工代客户办理</el-tag>
            </div>
          </template>
          <CustomerSelect v-model="customerInput" width="100%" placeholder="输入或选择客户编号" />
          <el-alert
            v-if="!customerId"
            class="mt-12"
            type="info"
            :closable="false"
            show-icon
            title="未指定客户：也可以在问题里点名客户；代办类业务（申购/转账等）最终都要确定客户。"
          />
          <el-alert
            v-else
            class="mt-12"
            type="success"
            :closable="false"
            show-icon
            :title="`当前以客户编号 ${customerId} 办理业务，服务端校验权限与归属，越权返回 403。`"
          />
          <div class="tiny muted mt-12">下拉列出当前身份有权查看的客户（接口未上线时退回手输编号）。归属校验在服务端，顾问与客户经理限名下客户。</div>
        </el-card>

        <el-card shadow="never">
          <template #header>
            <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><ClipboardCheck :size="15" /> 8 类业务意图与角色（OQ-06）</h3>
          </template>
          <div v-for="it in intents" :key="it[0]" style="padding:7px 0;border-bottom:1px dashed var(--border)">
            <div class="row between"><span class="strong small">{{ it[0] }}</span><span class="tiny muted">{{ it[1] }}</span></div>
            <div class="tiny muted" style="margin-top:3px">{{ it[2] }}</div>
          </div>
          <el-alert class="mt-12" type="warning" :closable="false" show-icon>
            <template #title><span style="font-size:11px">申购 &gt; 1 万元、赎回 &gt; 1 万份、转账 &gt; 5 万元需要二次确认（FR-504）；令牌绑定经办人，5 分钟内有效。</span></template>
          </el-alert>
        </el-card>

        <el-card shadow="never">
          <template #header>
            <h3 style="display:flex;align-items:center;gap:8px;font-size:14px;margin:0;color:var(--navy-900)"><TimerReset :size="15" /> 状态说明</h3>
          </template>
          <el-descriptions :column="1" size="small" border>
            <el-descriptions-item><template #label>追问</template>参数缺失时由服务端追问，直接回复补充</el-descriptions-item>
            <el-descriptions-item><template #label>候选消歧</template>同名客户点序号、模糊产品点代码</el-descriptions-item>
            <el-descriptions-item><template #label>确认卡片</template>点"确认"发送 confirm_token 走对话入口</el-descriptions-item>
            <el-descriptions-item><template #label>拒绝</template>权限（403）或适当性（1005）不通过，红色提示</el-descriptions-item>
          </el-descriptions>
        </el-card>
      </template>
    </ChatWorkspace>
  </div>
</template>
