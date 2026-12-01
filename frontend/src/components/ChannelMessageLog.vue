<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, RefreshCw } from 'lucide-vue-next'

import { api, message, query } from '../api/client'
import type { MessageLog, Page } from '../api/types'
import { displayDate } from '../dates'
import { useWorkspace } from '../stores/workspace'

const props = defineProps<{ channelId: string }>()
const store = useWorkspace()
const zone = computed(() => store.user?.timezone ?? 'Asia/Shanghai')
const open = ref(false)
const status = ref('')
const reason = ref('')
const busy = ref(false)
const error = ref('')
const entries = ref<MessageLog[]>([])
const states = {
  received: '已接收', filtered_out: '已过滤', queued_batch: '等待聚合', processed: '已处理', failed: '失败',
} as const
let generation = 0

async function load() {
  const current = ++generation
  busy.value = true
  error.value = ''
  try {
    const data = await api<Page<MessageLog>>('/logs/messages' + query({
      channel_id: props.channelId, process_status: status.value, filter_reason: reason.value.trim(), limit: 20,
    }))
    if (current === generation) entries.value = data.items
  } catch (e) {
    if (current === generation) error.value = message(e)
  } finally {
    if (current === generation) busy.value = false
  }
}

watch([open, status], () => { if (open.value) void load() })
</script>

<template>
  <details class="setting-details" @toggle="open = ($event.target as HTMLDetailsElement).open">
    <summary>最近 20 条消息命中记录 <ChevronDown :size="16" /></summary>
    <form class="form-stack" @submit.prevent="load">
      <div class="form-grid">
        <label>处理状态<select v-model="status"><option value="">全部</option><option v-for="(label, key) in states" :key="key" :value="key">{{ label }}</option></select></label>
        <label>过滤原因<input v-model="reason" maxlength="128" placeholder="例如 rule:keyword" /></label>
      </div>
      <button class="button small" :disabled="busy"><RefreshCw :size="15" />{{ busy ? '读取中…' : '刷新记录' }}</button>
    </form>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-else-if="busy && !entries.length" class="empty compact">正在读取消息…</p>
    <p v-else-if="!entries.length" class="empty compact">暂无匹配的消息记录</p>
    <div v-else class="message-list">
      <article v-for="item in entries" :key="item.id" class="evidence-item">
        <div class="evidence-heading"><strong>{{ item.sender_name }}</strong><time>{{ displayDate(item.received_at, zone) }}</time></div>
        <small>{{ states[item.process_status] }} <code v-if="item.filter_reason">{{ item.filter_reason }}</code></small>
        <p v-if="item.excerpt">{{ item.excerpt }}</p>
        <p v-else class="muted">{{ item.msg_type }}</p>
      </article>
    </div>
  </details>
</template>

<style scoped>
.message-list { display: grid; gap: 7px; margin-top: 10px; }
code { overflow-wrap: anywhere; }
</style>
