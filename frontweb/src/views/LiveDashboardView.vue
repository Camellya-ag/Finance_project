<script setup>
import { store } from '../store.js'
</script>

<template>
  <div>
    <div class="page-heading"><div><h1 class="page-title">欢迎，{{ store.user?.name }}</h1><p class="page-desc">{{ store.currentRole.label }} · 已连接后端</p></div></div>
    <section class="card card-pad">
      <h2 class="card-title">可用功能</h2>
      <p class="muted small">知识问答支持逐段回复与来源引用；产品目录支持筛选、分页、详情及适当性核验。</p>
      <div class="row" style="flex-wrap:wrap">
        <router-link v-if="store.can('customer-service')" class="btn btn-primary" to="/customer-service">智能客服</router-link>
        <router-link class="btn" to="/products">产品目录与适当性检查</router-link>
        <router-link v-if="store.can('knowledge')" class="btn" to="/knowledge">知识库管理</router-link>
      </div>
    </section>
    <div class="notice gold mt-16">画像、风评、投顾、风控、工单、数据分析、图谱及业务操作：该功能后端尚未上线。</div>
  </div>
</template>
