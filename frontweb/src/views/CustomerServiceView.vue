<script setup>
import { ref } from 'vue'
import {
  Headset, ShieldCheck, Wallet,
} from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import { store } from '../store'

const chatRef = ref(null)

// OQ-42：欢迎语在空会话时与示例问题一起展示（不再作为预置消息）
const welcome = '您好，我是 XX 科技智能财富管家。我可以为您解答产品信息、申购流程、监管政策等常见问题，引用知识库时会附上来源。请问有什么可以帮您？'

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
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">智能客服 Agent</span></template>
      <template #extra>
        <el-tag type="primary" effect="light"><ShieldCheck :size="12" style="vertical-align:-2px;margin-right:3px" />只读检索</el-tag>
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
      :welcome="welcome"
      :suggestions="suggestions"
      placeholder="输入产品、政策或流程问题…"
    >
      <template #context>
        <el-card v-if="store.role === 'customer'">
          <template #header><div class="row between wrap"><h3 class="row small strong"><Wallet :size="15" /> 本人业务（只读）</h3><el-tag size="small" type="success">Token 身份</el-tag></div></template>
          <div>
            <el-descriptions :column="1" border size="small"><el-descriptions-item><template #label>可见范围</template>仅本人持仓与进度</el-descriptions-item>
<el-descriptions-item><template #label>办理权限</template>无（办理走员工）</el-descriptions-item></el-descriptions>
            <el-alert class="mt-12" type="info" :closable="false" show-icon title="身份取自登录 Token，请求体中的 customer_id 不决定归属。" />
          </div>
        </el-card>

      </template>
    </ChatWorkspace>
  </div>
</template>
