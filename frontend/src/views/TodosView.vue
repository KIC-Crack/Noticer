
<script setup lang="ts">
import {
  ArrowUpRight, CalendarClock, CalendarDays, Check, ChevronLeft, ChevronRight, CircleAlert,
  ClipboardList, Inbox, Plus, Search,
} from 'lucide-vue-next'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api, message, query } from '../api/client'
import type { Page, Todo } from '../api/types'
import TodoDrawer from '../components/TodoDrawer.vue'
import { dayString, displayDate, safeUrl, utcDate } from '../dates'
import { useWorkspace } from '../stores/workspace'

const store = useWorkspace()
const route = useRoute()
const router = useRouter()
const inbox = computed(() => route.name === 'inbox')
const zone = store.user?.timezone ?? 'Asia/Shanghai'
const filters = [
  { key: 'overdue', label: '已逾期', icon: CircleAlert, tone: 'red' },
  { key: 'due_today', label: '今日截止', icon: CalendarClock, tone: 'amber' },
  { key: 'due_7d', label: '未来 7 天', icon: CalendarDays, tone: 'blue' },
  { key: 'active_total', label: '全部活跃', icon: ClipboardList, tone: 'green' },
] as const
const filter = ref<(typeof filters)[number]['key']>('active_total')
const listStatus = ref('todo,in_progress')
const search = ref('')
const priority = ref('')
const category = ref('')
const categories = ref<string[]>([])
const manualCheck = ref(false)
const sort = ref('due_asc')
const page = ref(1)
const result = ref<Page<Todo>>({ items: [], total: 0, page: 1, page_size: 12 })
const error = ref('')
const busy = ref(false)
const action = ref('')
const createOpen = ref(false)
const opened = computed(() => typeof route.query.todo === 'string' ? route.query.todo : '')
const priorityLabel = { urgent: '紧急', high: '高优', medium: '普通', low: '低优' }
const statusLabel = { todo: '待办', in_progress: '进行中', pending_confirm: '待确认', done: '已完成', ignored: '已忽略', cancelled: '已取消' }
let generation = 0

function dueFilters() {
  if (inbox.value || listStatus.value !== 'todo,in_progress') return {}
  const at = new Date()
  if (filter.value === 'overdue') return { due_before: at.toISOString() }
  if (filter.value === 'due_today') return {
    due_after: utcDate(dayString(zone) + 'T00:00', zone),
    due_before: new Date(Date.parse(utcDate(dayString(zone, 1) + 'T00:00', zone)!) - 1).toISOString(),
  }
  if (filter.value === 'due_7d') return {
    due_after: at.toISOString(),
    due_before: new Date(Date.parse(utcDate(dayString(zone, 7) + 'T00:00', zone)!) - 1).toISOString(),
  }
  return {}
}

async function load() {
  const current = ++generation
  busy.value = true
  error.value = ''
  try {
    const data = await api<Page<Todo>>('/todos' + query({
      status: inbox.value ? 'pending_confirm' : listStatus.value, q: search.value,
      priority: priority.value, category: category.value, requires_manual_check: manualCheck.value || undefined,
      sort: sort.value, page: page.value, page_size: 12, ...dueFilters(),
    }))
    if (current !== generation) return
    if (!data.items.length && data.total && page.value > 1) { page.value--; return }
    result.value = data
  } catch (e) { if (current === generation) error.value = message(e) }
  finally { if (current === generation) busy.value = false }
}

async function loadCategories() {
  if (inbox.value) return
  try { categories.value = (await api<{ items: string[] }>('/todos/categories')).items }
  catch (e) { store.notify(message(e)) }
}
onMounted(loadCategories)

watch([search, priority, category, manualCheck, filter, sort, listStatus], () => { page.value = 1 })
watch([search, priority, category, manualCheck, filter, sort, listStatus, page, inbox], (_, __, cleanup) => {
  const timer = setTimeout(load, 140)
  cleanup(() => clearTimeout(timer))
}, { immediate: true })

function chooseFilter(key: (typeof filters)[number]['key']) {
  listStatus.value = 'todo,in_progress'
  filter.value = key
}

async function open(id: string) {
  await router.replace({ query: { ...route.query, todo: id } })
}
async function close() {
  createOpen.value = false
  if (opened.value) {
    const edited = { ...route.query }
    delete edited.todo
    await router.replace({ query: edited })
  }
}
async function saved() {
  await close()
  await Promise.all([load(), loadCategories(), store.refresh().catch(() => {})])
}
async function change(id: string, verb: string, label: string) {
  action.value = id
  error.value = ''
  try {
    await api('/todos/' + id + '/' + verb, { method: 'POST' })
    store.notify(label)
    await Promise.all([load(), store.refresh().catch(() => {})])
  } catch (e) { error.value = message(e) }
  finally { action.value = '' }
}
function deadline(todo: Todo) {
  if (!todo.due_at) return todo.due_raw_text || '无截止时间'
  const milliseconds = new Date(todo.due_at).getTime() - Date.now()
  if (todo.due_precision === 'exact_minute' && milliseconds > 0 && milliseconds <= 24 * 3600000) {
    const hours = Math.floor(milliseconds / 3600000)
    return hours > 0 ? '还剩 ' + hours + ' 小时' : '还剩 ' + Math.max(1, Math.floor(milliseconds / 60000)) + ' 分钟'
  }
  return displayDate(todo.due_at, zone, todo.due_precision !== 'exact_date')
}
</script>

<template>
  <header class="page-header">
    <div>
      <h1>{{ inbox ? '收件箱' : '待办看板' }}</h1>
      <p>{{ inbox ? '核对来源后，将需要处理的通知加入待办。' : '查看截止时间、处理进度和通知原文。' }}</p>
    </div>
    <button v-if="!inbox" class="button primary" @click="createOpen = true"><Plus :size="19" /> 新建待办</button>
    <span v-else class="tag amber-tone">{{ store.summary?.inbox_pending ?? 0 }} 条待确认</span>
  </header>

  <section v-if="!inbox" class="metrics" aria-label="待办快筛">
    <button v-for="metric in filters" :key="metric.key" class="metric panel" :class="[metric.tone, { chosen: filter === metric.key && listStatus === 'todo,in_progress' }]" @click="chooseFilter(metric.key)">
      <component :is="metric.icon" :size="19" />
      <strong>{{ store.summary?.[metric.key] ?? '—' }}</strong>
      <span>{{ metric.label }}</span>
    </button>
  </section>

  <section class="list-section">
    <div class="list-head">
      <h2>{{ inbox ? '待确认通知' : '待办列表' }} <span>{{ result.total }}</span></h2>
    </div>
    <div class="toolbar">
      <label class="search"><Search :size="18" /><input v-model="search" type="search" aria-label="搜索待办" placeholder="搜索标题、说明或来源" /></label>
      <select v-if="!inbox" v-model="listStatus" aria-label="待办状态">
        <option value="todo,in_progress">活跃待办</option><option value="todo">待办</option>
        <option value="in_progress">进行中</option><option value="done">已完成</option>
        <option value="cancelled">已取消</option><option value="ignored">已忽略</option>
      </select>
      <select v-if="!inbox" v-model="priority" aria-label="按优先级筛选">
        <option value="">所有优先级</option><option v-for="(label, key) in priorityLabel" :key="key" :value="key">{{ label }}</option>
      </select>
      <select v-if="!inbox" v-model="sort" aria-label="排序">
        <option value="due_asc">按截止时间</option><option value="priority_desc">按优先级</option><option value="updated_desc">最近更新</option>
      </select>
      <select v-if="!inbox" v-model="category" aria-label="待办分类">
        <option value="">所有分类</option><option v-for="item in categories" :key="item" :value="item">{{ item }}</option>
      </select>
      <label v-if="!inbox" class="check"><input v-model="manualCheck" type="checkbox" /> 仅看需手动核查</label>
    </div>
    <div v-if="error" class="error" role="alert">{{ error }} <button class="text-button" @click="load">重试</button></div>
    <div v-if="busy && !result.items.length" class="panel empty">正在加载…</div>
    <div v-else-if="!result.items.length" class="panel empty">
      <component :is="inbox ? Inbox : CalendarDays" :size="29" :stroke-width="1.45" />
      <strong>{{ inbox ? '暂无待确认通知' : '当前筛选下没有待办' }}</strong>
    </div>
    <article v-for="todo in result.items" :key="todo.id" class="todo-card panel" :class="'priority-' + todo.priority">
      <div class="todo-main">
        <div>
          <div class="todo-heading">
            <button class="todo-title" @click="open(todo.id)">{{ todo.title }}</button>
            <span v-if="inbox" class="tag amber-tone">{{ Math.round(todo.confidence * 100) }}% 置信度</span>
            <span v-else class="tag" :class="'tag-' + todo.priority">{{ priorityLabel[todo.priority] }}</span>
          </div>
          <p v-if="inbox && todo.ai_reasoning" class="todo-description">{{ todo.ai_reasoning }}</p>
          <blockquote v-if="inbox && todo.latest_excerpt">{{ todo.latest_excerpt }}</blockquote>
          <p v-else-if="!inbox && todo.description" class="todo-description">{{ todo.description }}</p>
          <div class="todo-meta">
            <span><CalendarClock :size="15" /> {{ deadline(todo) }}</span>
            <span v-if="todo.primary_channel_name">{{ todo.primary_channel_name }} <template v-if="todo.source_count > 1">· {{ todo.source_count }} 条来源</template></span>
            <span v-if="todo.status !== 'todo' && !inbox">{{ statusLabel[todo.status] }}</span>
            <span v-if="todo.requires_manual_check" class="tag warn">需手动核查</span>
          </div>
        </div>
        <div v-if="!inbox" class="card-actions">
          <a v-if="safeUrl(todo.action_url)" class="icon-button" :href="safeUrl(todo.action_url)" target="_blank" rel="noopener noreferrer" aria-label="打开操作链接"><ArrowUpRight :size="19" /></a>
          <button v-if="['todo', 'in_progress'].includes(todo.status)" class="icon-button complete" aria-label="标为完成" :disabled="action === todo.id" @click="change(todo.id, 'complete', '已标为完成')"><Check :size="19" /></button>
          <button v-else class="text-button" :disabled="action === todo.id" @click="change(todo.id, 'reopen', '已重新打开')">重新打开</button>
        </div>
      </div>
      <div v-if="inbox" class="inbox-actions">
        <button class="button primary small" :disabled="action === todo.id" @click="change(todo.id, 'confirm', '已加入待办')">确认加入待办</button>
        <button class="button small" @click="open(todo.id)">修改后加入</button>
        <button class="text-button" :disabled="action === todo.id" @click="change(todo.id, 'dismiss', '已忽略通知')">忽略</button>
      </div>
    </article>
    <div v-if="result.total > result.page_size" class="pager">
      <button class="icon-button" :disabled="page <= 1" aria-label="上一页" @click="page--"><ChevronLeft :size="19" /></button>
      <span>{{ page }} / {{ Math.ceil(result.total / result.page_size) }}</span>
      <button class="icon-button" :disabled="page * result.page_size >= result.total" aria-label="下一页" @click="page++"><ChevronRight :size="19" /></button>
    </div>
  </section>
  <TodoDrawer v-if="createOpen || opened" :key="opened || 'create'" :id="opened || undefined" @close="close" @saved="saved" />
</template>
