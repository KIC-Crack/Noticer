
<script setup lang="ts">
import { ChevronLeft, ChevronRight, Layers3, RefreshCw, Search, SlidersHorizontal } from 'lucide-vue-next'
import { ref, watch } from 'vue'

import { api, message, query } from '../api/client'
import type { Channel, FilterRules, Page, Platform } from '../api/types'
import ChannelMessageLog from '../components/ChannelMessageLog.vue'
import Drawer from '../components/Drawer.vue'
import { useWorkspace } from '../stores/workspace'

const store = useWorkspace()
const platforms = [
  { key: 'wechat_linux', label: '微信' }, { key: 'dingtalk', label: '钉钉' }, { key: 'chaoxing', label: '学习通' },
] as const
const platform = ref<Platform>('wechat_linux')
const search = ref('')
const onlyEnabled = ref(false)
const page = ref(1)
const list = ref<Page<Channel>>({ items: [], total: 0, page: 1, page_size: 20 })
const editing = ref<Channel | null>(null)
const busy = ref(false)
const syncing = ref(false)
const error = ref('')
const saveError = ref('')
const saving = ref(false)
const labels: Record<string, string> = { group: '群聊', direct: '私聊', official_account: '公众号', course: '课程' }
const textRules = [
  ['allow_senders', '放行发件人'], ['block_senders', '屏蔽发件人'],
  ['include_keywords', '包含关键词'], ['exclude_keywords', '噪声词'], ['include_regexes', '匹配正则'],
] as const
const toggles = [
  ['always_pass_announcement', '放行群公告'], ['always_pass_at_all', '放行 @所有人'],
  ['always_pass_at_me', '放行 @我'], ['enable_image_vision', '采集通知图片'], ['group_by_sender', '按发件人分别聚合'],
] as const
let generation = 0

async function load() {
  const id = ++generation
  busy.value = true
  error.value = ''
  try {
    const data = await api<Page<Channel>>('/channels' + query({
      platform: platform.value, q: search.value, is_enabled: onlyEnabled.value || undefined, page: page.value,
    }))
    if (generation !== id) return
    if (!data.items.length && data.total && page.value > 1) { page.value--; return }
    list.value = data
  } catch (e) { if (generation === id) error.value = message(e) }
  finally { if (generation === id) busy.value = false }
}

watch([platform, search, onlyEnabled], () => { page.value = 1 })
watch([platform, search, onlyEnabled, page], (_, __, cleanup) => {
  const timer = setTimeout(load, 120)
  cleanup(() => clearTimeout(timer))
}, { immediate: true })

async function sync() {
  syncing.value = true
  error.value = ''
  try {
    await api('/adapters/' + platform.value + '/sync-channels', { method: 'POST' })
    await load()
    store.notify('会话列表已同步')
  } catch (e) { error.value = message(e) }
  finally { syncing.value = false }
}

function edit(row: Channel) {
  saveError.value = ''
  editing.value = JSON.parse(JSON.stringify(row))
}

function updateList(key: typeof textRules[number][0], value: string) {
  if (editing.value) editing.value.filter_rules[key] = value.split('\n')
}

async function save() {
  const row = editing.value
  if (!row) return
  saving.value = true
  saveError.value = ''
  try {
    const rules: FilterRules = { ...row.filter_rules }
    for (const [key] of textRules) rules[key] = rules[key].map(value => value.trim()).filter(Boolean)
    await api('/channels/' + row.id, { method: 'PATCH', body: {
      alias_name: row.alias_name || null, is_enabled: row.is_enabled, filter_mode: row.filter_mode,
      window_seconds: row.window_seconds, default_category: row.default_category || null, filter_rules: rules,
    } })
    editing.value = null
    store.notify('频道规则已保存')
    await load()
  } catch (e) { saveError.value = message(e) }
  finally { saving.value = false }
}
</script>

<template>
  <header class="page-header">
    <div><h1>监听频道</h1><p>选择采集会话，并为每个会话设置过滤规则。</p></div>
    <button v-if="platform === 'wechat_linux'" class="button primary" :disabled="syncing" @click="sync"><RefreshCw :size="17" />{{ syncing ? '同步中…' : '同步微信群列表' }}</button>
  </header>

  <div class="tabs" aria-label="选择平台">
    <button v-for="item in platforms" :key="item.key" class="tab" :class="{ current: item.key === platform }" @click="platform = item.key">
      {{ item.label }} <small v-if="item.key !== 'wechat_linux'">预留</small>
    </button>
  </div>
  <div class="toolbar">
    <label class="search"><Search :size="18" /><input v-model="search" type="search" placeholder="搜索群聊或联系人" aria-label="搜索频道" /></label>
    <label class="check inline"><input v-model="onlyEnabled" type="checkbox" /> 仅看已启用</label>
  </div>
  <div v-if="error" class="error" role="alert">{{ error }}</div>
  <div v-if="busy" class="panel empty">正在读取频道…</div>
  <div v-else-if="!list.items.length" class="panel empty"><Layers3 :size="28" /><strong>暂无匹配的频道</strong></div>
  <section v-else class="panel channel-list">
    <button v-for="item in list.items" :key="item.id" class="channel-row" @click="edit(item)">
      <span class="channel-avatar"><Layers3 :size="19" /></span>
      <span class="channel-copy"><strong>{{ item.alias_name || item.display_name }}</strong><small>{{ labels[item.channel_type] ?? item.channel_type }}<template v-if="item.alias_name"> · {{ item.display_name }}</template></small></span>
      <span class="tag" :class="item.is_enabled ? 'green-tone' : 'neutral-tone'">{{ item.is_enabled ? '监听中' : '未启用' }}</span>
      <SlidersHorizontal :size="18" class="muted channel-icon" />
    </button>
  </section>
  <div v-if="list.total > list.page_size" class="pager">
    <button class="icon-button" :disabled="page <= 1" aria-label="上一页" @click="page--"><ChevronLeft :size="19" /></button>
    <span>{{ page }} / {{ Math.ceil(list.total / list.page_size) }}</span>
    <button class="icon-button" :disabled="page * list.page_size >= list.total" aria-label="下一页" @click="page++"><ChevronRight :size="19" /></button>
  </div>

  <Drawer v-if="editing" title="频道规则" @close="editing = null">
    <form class="drawer-body form-stack" @submit.prevent="save">
      <div><h3>{{ editing.display_name }}</h3><small class="muted">{{ editing.external_channel_id }}</small></div>
      <label class="check"><input v-model="editing.is_enabled" type="checkbox" /> 启用监听</label>
      <label>过滤模式<select v-model="editing.filter_mode"><option value="all">全员监听</option><option value="rule_match">规则匹配</option></select></label>
      <div class="form-grid">
        <label>频道别名<input v-model="editing.alias_name" maxlength="128" /></label>
        <label>默认分类<input v-model="editing.default_category" maxlength="64" /></label>
        <label>聚合窗口（秒）<input v-model.number="editing.window_seconds" type="number" min="1" max="180" required /></label>
        <label>最短文本长度<input v-model.number="editing.filter_rules.min_text_length" type="number" min="0" max="100" required /></label>
      </div>
      <label v-for="[key, label] in textRules" :key="key">{{ label }} <small>每行一项</small>
        <textarea :value="editing.filter_rules[key].join('\n')" rows="2" @input="updateList(key, ($event.target as HTMLTextAreaElement).value)" />
      </label>
      <div class="form-grid">
        <label v-for="[key, label] in toggles" :key="key" class="check"><input v-model="editing.filter_rules[key]" type="checkbox" /> {{ label }}</label>
      </div>
      <div v-if="saveError" class="error" role="alert">{{ saveError }}</div>
      <button class="button primary" :disabled="saving">{{ saving ? '正在保存…' : '保存规则' }}</button>
    </form>
    <div class="message-log-drawer"><ChannelMessageLog :channel-id="editing.id" /></div>
  </Drawer>
</template>

<style scoped>
.message-log-drawer { padding: 0 21px 24px; }
</style>
