
<script setup lang="ts">
import { Activity, Bell, CalendarCheck, Inbox, Layers3, LogOut, Settings2 } from 'lucide-vue-next'
import { computed, onMounted, onUnmounted, watch } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'

import { message } from './api/client'
import { useWorkspace } from './stores/workspace'
import LoginView from './views/LoginView.vue'

const store = useWorkspace()
const route = useRoute()
const menu = [
  { to: '/', label: '待办', icon: CalendarCheck },
  { to: '/inbox', label: '收件箱', icon: Inbox },
  { to: '/channels', label: '频道', icon: Layers3 },
  { to: '/settings', label: '设置', icon: Settings2 },
]
const wechat = computed(() => store.adapters.find(adapter => adapter.platform === 'wechat_linux'))
const live = computed(() => wechat.value?.health_status === 'online')
const healthText = computed(() => ({
  online: '微信在线', offline: '微信离线', waiting_qr_login: '等待扫码', key_extracting: '准备数据源', degraded: '采集异常',
}[wechat.value?.health_status ?? 'offline']))
let ticker: ReturnType<typeof setInterval> | undefined

async function update() {
  await store.refresh().catch(() => {})
}
watch(() => store.user, update)
onMounted(() => {
  void store.initialize()
  ticker = setInterval(update, 15000)
  window.addEventListener('noticer-session-expired', store.clear)
})
onUnmounted(() => {
  clearInterval(ticker)
  window.removeEventListener('noticer-session-expired', store.clear)
})
</script>

<template>
  <div v-if="!store.ready" class="initial-state"><Bell :size="26" /><span>正在加载 Noticer</span></div>
  <LoginView v-else-if="!store.user" />
  <div v-else class="shell">
    <aside class="sidebar">
      <RouterLink to="/" class="brand"><span class="brand-icon"><Bell :size="21" /></span>Noticer</RouterLink>
      <nav class="navigation" aria-label="主导航">
        <RouterLink v-for="item in menu" :key="item.to" :to="item.to" :class="{ selected: route.path === item.to }">
          <component :is="item.icon" :size="20" :stroke-width="1.8" />
          <span>{{ item.label }}</span>
          <span v-if="item.to === '/inbox' && store.summary?.inbox_pending" class="nav-count">
            {{ store.summary.inbox_pending }}
          </span>
        </RouterLink>
      </nav>
      <div class="shell-footer">
        <RouterLink to="/settings" class="health-label"><Activity :size="16" /><i :class="{ live }" />{{ healthText }}</RouterLink>
        <div class="account">
          <span class="avatar">{{ store.user.username.slice(0, 1).toUpperCase() }}</span>
          <span>{{ store.user.username }}</span>
          <button aria-label="退出登录" class="icon-button" @click="store.logout().catch(e => store.notify(message(e)))">
            <LogOut :size="17" />
          </button>
        </div>
      </div>
    </aside>
    <header class="mobile-bar">
      <RouterLink to="/" class="brand"><span class="brand-icon"><Bell :size="18" /></span>Noticer</RouterLink>
      <RouterLink to="/settings" class="health-label"><i :class="{ live }" />{{ healthText }}</RouterLink>
    </header>
    <main class="workspace"><RouterView :key="route.path" /></main>
  </div>
  <div v-if="store.notice" class="toast" role="status">{{ store.notice }}</div>
</template>
