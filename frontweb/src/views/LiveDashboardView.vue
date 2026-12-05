<script setup>
import { store } from '../store.js'
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">欢迎，{{ store.user?.name }}</span></template>
      <template #extra><el-text type="info" size="small">{{ store.currentRole.label }} · 已连接后端</el-text></template>
    </el-page-header>
    <el-card>
      <template #header><h2 class="row small strong">可用功能</h2></template>
      <p class="muted small">知识问答支持逐段回复与来源引用；产品目录支持筛选、分页、详情及适当性核验。</p>
      <div class="row mt-12" style="flex-wrap:wrap">
        <el-button v-if="store.can('customer-service')" type="primary" @click="$router.push('/customer-service')">智能客服</el-button>
        <el-button @click="$router.push('/products')">产品目录与适当性检查</el-button>
        <el-button v-if="store.can('knowledge')" @click="$router.push('/knowledge')">知识库管理</el-button>
      </div>
    </el-card>
    <el-alert class="mt-16" type="warning" :closable="false" show-icon
      title="投顾、风控、工单及业务操作：该功能后端尚未上线。" />
  </div>
</template>
