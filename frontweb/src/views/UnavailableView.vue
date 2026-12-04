<script setup>
import { useRoute, useRouter } from 'vue-router'
const route = useRoute()
const router = useRouter()
</script>

<template>
  <section>
    <el-alert class="mb-16" type="warning" :closable="false" show-icon title="该功能后端尚未上线" />
    <div class="page-heading"><div><h1 class="page-title">{{ route.meta.title }}</h1><p class="page-desc">功能上线后即可使用。当前可使用智能客服、产品目录和适当性检查。</p></div></div>
    <el-button type="primary" @click="router.push('/products')">查看产品目录</el-button>
  </section>
</template>
