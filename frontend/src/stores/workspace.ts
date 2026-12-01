
import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '../api/client'
import type { Adapter, Summary, User } from '../api/types'

export const useWorkspace = defineStore('workspace', () => {
  const user = ref<User | null>(null)
  const ready = ref(false)
  const summary = ref<Summary | null>(null)
  const adapters = ref<Adapter[]>([])
  const notice = ref('')
  let timer: ReturnType<typeof setTimeout> | undefined

  async function initialize() {
    try { user.value = await api<User>('/auth/me') }
    catch { user.value = null }
    finally { ready.value = true }
  }

  async function login(username: string, password: string) {
    user.value = await api<User>('/auth/login', { method: 'POST', body: { username, password } })
  }

  function clear() {
    user.value = null
    summary.value = null
    adapters.value = []
  }

  async function logout(all_devices = false) {
    await api('/auth/logout', { method: 'POST', body: { all_devices } })
    clear()
  }

  async function refresh() {
    if (user.value) {
      const [metrics, health] = await Promise.all([
        api<Summary>('/todos/summary'), api<Adapter[]>('/adapters'),
      ])
      if (user.value) {
        summary.value = metrics
        adapters.value = health
      }
    }
  }

  function notify(content: string) {
    notice.value = content
    clearTimeout(timer)
    timer = setTimeout(() => notice.value = '', 3600)
  }

  return { user, ready, summary, adapters, notice, initialize, login, clear, logout, refresh, notify }
})
