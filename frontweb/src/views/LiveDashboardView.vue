<script setup>
import { computed } from 'vue'
import {
  LayoutGrid, Sparkles, Database, UserRound,
} from 'lucide-vue-next'
import { store } from '../store.js'
import TodoWorkOrderPanel from '../components/TodoWorkOrderPanel.vue'

// 工作台统计卡：只展示前端可推导的真实信息（可用菜单数、当前身份、平台事实），不编造业务 KPI。
const MENU_KEYS = ['customer-service', 'advisor', 'analyst', 'operator', 'products', 'profile', 'assessment', 'graph', 'workorders', 'knowledge']
const availableCount = computed(() => MENU_KEYS.filter((k) => store.can(k)).length)
const stats = computed(() => [
  { icon: LayoutGrid, value: String(availableCount.value), label: '当前身份可用功能', tone: 'navy' },
  { icon: UserRound, value: store.currentRole.label, label: '当前登录身份', tone: 'gold' },
  { icon: Sparkles, value: '5 类', label: '智能 Agent（客服/投顾/风控/分析/操作）', tone: 'green' },
  { icon: Database, value: '4 项', label: '核心技术（RAG · GraphRAG · NL2SQL · NL2API）', tone: 'purple' },
])
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">欢迎，{{ store.user?.name }}</span></template>
      <template #extra><el-text type="info" size="small">{{ store.currentRole.label }} · 已连接后端</el-text></template>
    </el-page-header>

    <!-- KPI 统计卡：数字大字号、说明小字号、图标在左；CSS Grid 统一等高，
         宽屏四列 / 中屏两列 / 窄屏一列；说明文字单行省略，悬停 el-tooltip 显示全文 -->
    <div class="kpi-grid mb-16">
      <div v-for="s in stats" :key="s.label" class="kpi-card glass">
        <div class="kpi-icon" :class="`kpi-${s.tone}`"><component :is="s.icon" :size="19" /></div>
        <div class="kpi-text">
          <div class="kpi-value">{{ s.value }}</div>
          <el-tooltip :content="s.label" placement="top" :show-after="200">
            <div class="kpi-label">{{ s.label }}</div>
          </el-tooltip>
        </div>
      </div>
    </div>

    <!-- 个人待办（2026-12-08）：需要当前用户处理的工单，面板内即可完成全部流转操作 -->
    <TodoWorkOrderPanel />

    <el-card>
      <template #header><h2 class="row small strong">可用功能</h2></template>
      <p class="muted small">知识问答支持逐段回复与来源引用；产品目录支持筛选、分页、详情及适当性核验。</p>
      <div class="row mt-12" style="flex-wrap:wrap">
        <el-button v-if="store.can('customer-service')" type="primary" @click="$router.push('/customer-service')">智能客服</el-button>
        <el-button v-if="store.can('analyst')" @click="$router.push('/analyst')">数据分析</el-button>
        <el-button v-if="store.can('graph')" @click="$router.push('/graph')">知识图谱</el-button>
        <el-button v-if="store.can('products')" @click="$router.push('/products')">{{ store.role === 'analyst' ? '产品目录' : '产品目录与适当性检查' }}</el-button>
        <el-button v-if="store.can('knowledge')" @click="$router.push('/knowledge')">知识库管理</el-button>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
/* 玻璃统计卡：浅色雾面外框（.glass 工具类），内部数字实色高对比。
   Grid 同列卡片天然等高（stretch），flex 内容垂直居中。 */
.kpi-grid { display: grid; gap: 16px; grid-template-columns: repeat(4, minmax(0, 1fr)); }
@media (max-width: 1100px) { .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 560px) { .kpi-grid { grid-template-columns: minmax(0, 1fr); } }
.kpi-card { display: flex; align-items: center; gap: 13px; padding: 16px 18px; border-radius: var(--radius); min-height: 78px; }
.kpi-icon { width: 40px; height: 40px; flex: 0 0 40px; border-radius: 11px; display: grid; place-items: center; }
.kpi-navy { background: rgba(18, 36, 68, 0.09); color: var(--navy-800); }
.kpi-gold { background: rgba(201, 168, 76, 0.16); color: #8a6b1f; }
.kpi-green { background: var(--green-soft); color: var(--green); }
.kpi-purple { background: var(--purple-soft); color: var(--purple); }
.kpi-text { min-width: 0; flex: 1; }
.kpi-value { font-size: 21px; font-weight: 700; color: var(--navy-900); letter-spacing: -.3px; line-height: 1.25; }
.kpi-label {
  font-size: 11.5px; color: var(--text-secondary); margin-top: 3px; line-height: 1.45;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
</style>
