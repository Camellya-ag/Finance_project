<script setup>
import { useRoute, useRouter } from 'vue-router'
const route = useRoute()
const router = useRouter()
</script>

<template>
  <section>
    <el-alert class="mb-16" type="warning" :closable="false" show-icon title="该功能后端尚未上线" />
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">{{ route.meta.title }}</span></template>
      <template #extra><el-text type="info" size="small">功能上线后即可使用。当前可使用智能客服、产品目录和适当性检查。</el-text></template>
    </el-page-header>
    <el-card>
      <el-empty description="该功能后端尚未上线，敬请期待">
        <el-button type="primary" @click="router.push('/products')">查看产品目录</el-button>
      </el-empty>
    </el-card>
  </section>
</template>
