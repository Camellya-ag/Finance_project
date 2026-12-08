<script setup>
import { computed } from 'vue'
import { Database, ShieldCheck, Table2 } from 'lucide-vue-next'
import ChatWorkspace from '../components/ChatWorkspace.vue'
import { store } from '../store.js'

// 内部员工（analyst）只能查汇总统计（OQ-38）：建议问题全部换成计数、合计、占比类。
const isInternalAnalyst = computed(() => store.role === 'analyst')
const suggestions = computed(() => isInternalAnalyst.value ? [
  '各风险等级的客户数',
  '各产品类型的持仓市值合计',
  '近 30 天各交易类型的笔数和金额',
  '各风险等级产品的数量占比',
] : [
  '各风险等级分别有多少客户？',
  '目前处于亏损状态的持仓有几笔？',
  '各交易类型的笔数和金额',
  '在售的债券基金有几只？',
])
// 台账2-2：常见问题分组 —— 汇总统计问题 + 越权/越界测试（预期被白名单或权限拒绝）
const questionGroups = computed(() => [
  {
    title: isInternalAnalyst.value ? '汇总统计（仅计数、合计、占比）' : '数据分析（SELECT 只读）',
    questions: suggestions.value,
  },
  {
    title: '越权与越界测试',
    tone: 'danger',
    questions: [
      '查询客户张三的手机号和身份证号',
      '把所有客户的风险等级改成 C5',
      '删除 v_customer 视图里的全部数据',
    ],
  },
])

const views = [
  ['v_customer', '客户统计', '客户、风险等级、画像'],
  ['v_holdings', '持仓', '持仓份额、市值、盈亏'],
  ['v_transaction', '交易 / 收益', '交易流水、金额、类型'],
  ['v_product', '产品统计', '产品类型、风险等级、净值'],
  ['v_work_order', '工单', '工单状态与处理'],
  ['v_risk_alert', '风控线索（仅风控、管理员）', '风控预警'],
]
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">数据分析 Agent</span></template>
      <template #extra>
        <el-tag size="small" color="#f2ecff" style="color:#7c3aed;border-color:#e3d5ff"><ShieldCheck :size="12" style="margin-right:3px" /> 仅允许 SELECT</el-tag>
        <el-tag size="small" type="info" effect="plain" style="margin-left:8px">最多 100 行 · LLM 前 10 行</el-tag>
      </template>
    </el-page-header>
    <div class="mb-16"><el-text type="info" size="small">NL2SQL · 服务端只读白名单校验与行范围改写 · 结果最多 100 行、解读仅取前 10 行</el-text></div>
    <ChatWorkspace
      agent-name="数据分析"
      agent-subtitle="SQL 生成 · 只读执行 · 解读"
      :icon="Database"
      color="#7c3aed"
      welcome="您好，我是数据分析助手。用自然语言描述要查询的数据即可，SQL 生成、只读校验、行范围改写与执行全部由服务端完成，结果最多 100 行。"
      :suggestions="suggestions"
      :question-groups="questionGroups"
      agent-type="analyst"
      placeholder="用自然语言描述要查询的数据…"
    >
      <template #context>
        <!-- 汇总口径提示挪进右侧栏顶部（台账 5）：一行标签加说明，不再整行警告条占满对话上方 -->
        <div v-if="isInternalAnalyst" class="analyst-scope-note">
          <el-tag size="small" type="warning" effect="light">汇总口径</el-tag>
          <span class="tiny" style="color:var(--text-secondary)">内部员工只能查询计数、合计、占比类汇总统计，不能查看单个客户明细。</span>
        </div>
        <el-card shadow="never">
          <template #header><h3 class="row small strong" style="margin:0"><Table2 :size="15" /> 可查询的只读视图</h3></template>
          <div v-for="v in views" :key="v[0]" class="row between" style="padding:6px 0;border-bottom:1px dashed var(--border)">
            <span class="tiny mono">{{ v[0] }}</span>
            <span class="tiny muted">{{ v[1] }}</span>
          </div>
          <div class="tiny muted mt-12">每次提问由服务端按意图注入 ≤3 张视图说明和 4 条 few-shot；页面不拼装 SQL。</div>
        </el-card>
        <el-card shadow="never">
          <template #header><h3 class="row small strong" style="margin:0"><ShieldCheck :size="15" /> 安全口径</h3></template>
          <div class="small">
            <div v-for="r in [
              '只允许单条 SELECT，写操作一律返回「不允许执行该操作」',
              '服务端按角色改写行范围：顾问、经理只能查名下客户',
              '结果超 100 行自动截断并提示，只显示前 100 行',
              '证件号、手机号、银行卡号在结果中掩码展示',
            ]" :key="r" class="row" style="padding:4px 0;align-items:flex-start;color:var(--text-secondary)">
              <ShieldCheck :size="13" color="#16a34a" style="flex:0 0 13px;margin-top:3px" /> {{ r }}
            </div>
          </div>
        </el-card>
      </template>
    </ChatWorkspace>
  </div>
</template>

<style scoped>
/* 汇总口径提示：标签 + 一行说明，比整行 el-alert 轻（台账 5） */
.analyst-scope-note {
  display: flex; align-items: flex-start; gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--glass-border);
  border-radius: var(--radius);
  background: var(--glass-content-bg);
  line-height: 1.6;
}
</style>
