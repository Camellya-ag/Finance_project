import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import { store } from './store'
import './styles/main.css'

// 服务式组件（ElMessage/ElMessageBox）由 JS 调用、不经模板，
// 按需插件不会为它们注入样式，必须在入口显式引入（依赖链含 overlay/input/button/badge/base）。
import 'element-plus/es/components/message/style/css.mjs'
import 'element-plus/es/components/message-box/style/css.mjs'

// 真实后端返回 401 时由 API 层派发，统一清空会话并回登录页
window.addEventListener('auth:expired', () => {
  if (!store.isLoggedIn) return
  store.logout('登录状态已失效，请重新登录')
  router.push({ name: 'login' })
})

window.addEventListener('auth:forbidden', () => {
  store.notify('您无权执行该操作（403）', 'error')
})

createApp(App).use(router).mount('#app')
