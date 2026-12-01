
<script setup lang="ts">
import { ArrowUpRight, Check, FileImage, History, MessageSquareText } from 'lucide-vue-next'
import { onMounted, reactive, ref } from 'vue'

import { api, message } from '../api/client'
import type { Precision, Priority, Status, Todo, TodoDetail } from '../api/types'
import { dateInput, displayDate, safeUrl, utcDate } from '../dates'
import { useWorkspace } from '../stores/workspace'
import Drawer from './Drawer.vue'

const props = defineProps<{ id?: string }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const store = useWorkspace()
const zone = store.user?.timezone ?? 'Asia/Shanghai'
const detail = ref<TodoDetail | null>(null)
const loading = ref(Boolean(props.id))
const busy = ref(false)
const error = ref('')
const form = reactive({
  title: '', description: '', category: '未分类', tags: '', due: '',
  due_precision: 'exact_minute' as Precision, priority: 'medium' as Priority,
  status: 'todo' as Status, action_url: '',
})
const priorities = { urgent: '紧急', high: '高优先级', medium: '普通', low: '低优先级' }
const statuses = { todo: '待办', in_progress: '进行中', pending_confirm: '待确认', done: '已完成', ignored: '已忽略', cancelled: '已取消' }
const actors: Record<string, string> = { ai: 'AI', user_web: '看板', muse_agent: 'Muse', system: '系统' }
const transitions: Record<Status, Status[]> = {
  pending_confirm: ['todo', 'ignored', 'cancelled'],
  todo: ['in_progress', 'done', 'ignored', 'cancelled'],
  in_progress: ['todo', 'done', 'ignored', 'cancelled'],
  done: ['todo'], ignored: ['todo'], cancelled: ['todo'],
}

async function load() {
  if (!props.id) return
  loading.value = true
  error.value = ''
  try {
    const row = await api<TodoDetail>('/todos/' + props.id)
    detail.value = row
    Object.assign(form, {
      title: row.title, description: row.description, category: row.category, tags: row.tags.join('，'),
      due: dateInput(row.due_at, zone), due_precision: row.due_precision === 'none' ? 'exact_minute' : row.due_precision,
      priority: row.priority, status: row.status, action_url: row.action_url ?? '',
    })
  } catch (e) { error.value = message(e) }
  finally { loading.value = false }
}
onMounted(load)

async function save(confirm = false) {
  busy.value = true
  error.value = ''
  try {
    let due = form.due
    if (due && form.due_precision === 'exact_date') due = due.slice(0, 10) + 'T23:59'
    const body = {
      title: form.title, description: form.description, category: form.category.trim() || '未分类',
      tags: form.tags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean),
      due_at: form.due_precision === 'fuzzy' ? null : utcDate(due, zone),
      due_precision: due || form.due_precision === 'fuzzy' ? form.due_precision : 'none',
      priority: form.priority, action_url: form.action_url || null,
    }
    if (props.id && detail.value) {
      await api<Todo>('/todos/' + props.id, {
        method: 'PATCH',
        body: { ...body, version: detail.value.version, status: confirm ? 'todo' : form.status },
      })
    } else {
      await api<Todo>('/todos', { method: 'POST', body })
    }
    store.notify(confirm ? '已加入待办' : '已保存待办')
    emit('saved')
  } catch (e) { error.value = message(e) }
  finally { busy.value = false }
}

function displayChange(key: string, value: unknown) {
  if (value === null || value === '') return '—'
  if (key === 'due_at' && typeof value === 'string') return displayDate(value, zone)
  if (key === 'status' && typeof value === 'string') return statuses[value as Status] ?? value
  return Array.isArray(value) ? value.join('、') : String(value)
}
</script>

<template>
  <Drawer :title="id ? '待办详情' : '新建待办'" @close="emit('close')">
    <p v-if="loading" class="empty compact">正在读取待办…</p>
    <div v-else class="drawer-body">
      <div v-if="error" class="error" role="alert">{{ error }} <button v-if="id" class="text-button" @click="load">重新读取</button></div>
      <form v-if="!id || detail" class="form-stack" @submit.prevent="save()">
        <label>标题<input v-model="form.title" required maxlength="200" /></label>
        <label>说明<textarea v-model="form.description" rows="3" maxlength="10000" /></label>
        <div class="form-grid">
          <label>截止时间 <small>{{ zone }}</small><input v-model="form.due" type="datetime-local" :disabled="form.due_precision === 'fuzzy'" /></label>
          <label>时间精度<select v-model="form.due_precision"><option value="exact_minute">精确到分钟</option><option value="exact_date">仅日期</option><option value="fuzzy">模糊时间</option></select></label>
          <label>优先级<select v-model="form.priority"><option v-for="(label, key) in priorities" :key="key" :value="key">{{ label }}</option></select></label>
          <label v-if="detail">状态<select v-model="form.status"><option v-for="status in [detail.status, ...transitions[detail.status]]" :key="status" :value="status">{{ statuses[status] }}</option></select></label>
          <label>分类<input v-model="form.category" maxlength="64" /></label>
          <label>标签 <small>用逗号分隔</small><input v-model="form.tags" /></label>
        </div>
        <label>操作链接<input v-model="form.action_url" type="url" placeholder="https://" /></label>
        <div class="form-actions">
          <button class="button primary" :disabled="busy"><Check :size="17" />{{ busy ? '正在保存…' : '保存待办' }}</button>
          <button v-if="detail?.status === 'pending_confirm'" type="button" class="button" :disabled="busy || !form.title.trim()" @click="save(true)">保存并通过</button>
        </div>
      </form>
      <section v-if="detail" class="evidence">
        <h3><MessageSquareText :size="18" /> 原文证据</h3>
        <div v-if="!detail.sources.length" class="empty compact">这条待办暂无会话来源。</div>
        <article v-for="source in detail.sources" :key="source.id" class="evidence-item">
          <div class="evidence-heading"><strong>{{ source.channel_name }}</strong><time>{{ displayDate(source.sent_at, zone) }}</time></div>
          <div class="muted">{{ source.sender_name }} <span v-if="source.recalled" class="tag warn">已撤回</span></div>
          <blockquote v-if="source.quote_excerpt">{{ source.quote_excerpt }}</blockquote>
          <p>{{ source.content_text || source.vision_text || source.excerpt_snapshot }}</p>
          <a v-if="safeUrl(source.card_url)" class="text-button" :href="safeUrl(source.card_url)" target="_blank" rel="noopener noreferrer">{{ source.card_title || '打开卡片' }} <ArrowUpRight :size="14" /></a>
          <a v-if="source.media_url" class="source-image" :href="source.media_url" target="_blank" rel="noopener noreferrer"><img :src="source.media_url" loading="lazy" alt="通知原图" /></a>
          <small v-else-if="source.expired" class="muted"><FileImage :size="14" /> 按留存策略仅保留来源摘要</small>
        </article>
      </section>
      <section v-if="detail" class="evidence">
        <h3><History :size="18" /> 变更记录</h3>
        <article v-for="revision in detail.revisions" :key="revision.id" class="evidence-item">
          <div class="evidence-heading"><strong>{{ actors[revision.actor] ?? revision.actor }}</strong><time>{{ displayDate(revision.created_at, zone) }}</time></div>
          <p>{{ revision.summary }}</p>
          <p v-if="revision.diff_json.due_at" class="muted">{{ displayChange('due_at', revision.diff_json.due_at.old) }} → {{ displayChange('due_at', revision.diff_json.due_at.new) }}</p>
          <p v-else-if="revision.diff_json.status" class="muted">{{ displayChange('status', revision.diff_json.status.old) }} → {{ displayChange('status', revision.diff_json.status.new) }}</p>
        </article>
      </section>
    </div>
  </Drawer>
</template>
