
<script setup lang="ts">
import { ArrowRight, Bell, LockKeyhole } from 'lucide-vue-next'
import { ref } from 'vue'

import { message } from '../api/client'
import { useWorkspace } from '../stores/workspace'

const store = useWorkspace()
const username = ref('admin')
const password = ref('')
const error = ref('')
const busy = ref(false)

async function submit() {
  busy.value = true
  error.value = ''
  try { await store.login(username.value, password.value) }
  catch (e) { error.value = message(e) }
  finally { busy.value = false }
}
</script>

<template>
  <main class="login-screen">
    <section class="login-card panel">
      <div class="brand"><span class="brand-icon"><Bell :size="22" /></span>Noticer</div>
      <h1>登录工作台</h1>
      <form class="form-stack" @submit.prevent="submit">
        <label>用户名<input v-model="username" autocomplete="username" required /></label>
        <label>密码<input v-model="password" type="password" autocomplete="current-password" required /></label>
        <div v-if="error" class="error" role="alert">{{ error }}</div>
        <button class="button primary wide" :disabled="busy">{{ busy ? '正在登录…' : '登录' }} <ArrowRight :size="17" /></button>
      </form>
      <div class="login-foot"><LockKeyhole :size="15" /> 个人通知与待办</div>
    </section>
  </main>
</template>
