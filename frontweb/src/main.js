import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import { store } from './store'
import './styles/main.css'

// 真实后端返回 401 时由 API 层派发，统一清空会话并回登录页
window.addEventListener('auth:expired', () => {
  if (!store.isLoggedIn) return
  store.logout('登录状态已失效，请重新登录')
  router.push({ name: 'login' })
})

createApp(App).use(router).mount('#app')
