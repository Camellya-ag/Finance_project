<script setup>
import { useRoute } from 'vue-router'
const route = useRoute()
</script>

<template>
  <section>
    <div class="notice gold mb-16" role="status">该功能后端尚未上线</div>
    <div class="page-heading"><div><h1 class="page-title">{{ route.meta.title }}</h1><p class="page-desc">功能上线后即可使用。当前可使用智能客服、产品目录和适当性检查。</p></div></div>
    <router-link class="btn btn-primary" to="/products">查看产品目录</router-link>
  </section>
</template>
