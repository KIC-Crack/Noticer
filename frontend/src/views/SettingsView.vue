
<script setup lang="ts">
import { Activity, BellRing, CalendarDays, ChevronDown, Copy, Database, KeyRound, Shield, Sparkles } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'

import { api, message } from '../api/client'
import type { LlmLog, NotificationRules, NotifyChannel, NotifyLog, Page, Settings } from '../api/types'
import ModelFields from '../components/ModelFields.vue'
import { displayDate } from '../dates'
import { useWorkspace } from '../stores/workspace'

const store = useWorkspace()
const config = ref<Settings | null>(null)
const rules = ref<NotificationRules | null>(null)
const logs = ref<(Page<LlmLog> & { prompt_tokens: number; completion_tokens: number }) | null>(null)
const sentLogs = ref<Page<NotifyLog> | null>(null)
const pii = ref('')
const countdown = ref('')
const icsUrl = ref('')
const confirmRotate = ref(false)
const error = ref('')
const busy = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const zone = store.user?.timezone ?? 'Asia/Shanghai'
const wechat = computed(() => store.adapters.find(adapter => adapter.platform === 'wechat_linux'))
const ssh = 'ssh -N -L 16080:127.0.0.1:16080 user@host'
const statusLabels: Record<string, string> = {
  online: '在线', offline: '离线', waiting_qr_login: '等待扫码', key_extracting: '准备数据源', degraded: '采集异常',
  pending: '待发送', queued: '等待 Muse 确认', sent: '已发送', fallback_sent: '备用通道已送达', failed: '失败',
  success: '成功', timeout: '超时', parse_error: '响应校验失败',
}
const channels: Record<NotifyChannel, string> = { muse_ilink: 'Muse', smtp: 'SMTP 邮件', webhook: '通用 Webhook' }

async function load() {
  try {
    const [cfg, notification, recent, outgoing] = await Promise.all([
      api<Settings>('/settings'), api<NotificationRules>('/notification-rules'),
      api<NonNullable<typeof logs.value>>('/logs/llm?days=7&page_size=5'),
      api<Page<NotifyLog>>('/logs/notifications?page_size=5'),
    ])
    config.value = cfg
    rules.value = notification
    logs.value = recent
    sentLogs.value = outgoing
    pii.value = cfg.pii_custom_regexes.join('\n')
    countdown.value = notification.countdown_hours.join(', ')
  } catch (e) { error.value = message(e) }
}
onMounted(load)

async function act(operation: () => Promise<void>) {
  busy.value = true
  error.value = ''
  try { await operation() }
  catch (e) { error.value = message(e) }
  finally { busy.value = false }
}
async function saveConfig() {
  if (!config.value) return
  const cfg = config.value
  const latest = cfg.latest_backup
  config.value = await api<Settings>('/settings', { method: 'PUT', body: {
    ...cfg, pii_custom_regexes: pii.value.split('\n').map(value => value.trim()).filter(Boolean),
    text_profile: { ...cfg.text_profile, base_url: cfg.text_profile.base_url || null },
    vision_profile: { ...cfg.vision_profile, base_url: cfg.vision_profile.base_url || null },
    muse_webhook_url: cfg.muse_webhook_url || null, fallback_webhook_url: cfg.fallback_webhook_url || null,
  } })
  config.value.latest_backup = latest
}
async function storeConfig() {
  await act(async () => { await saveConfig(); store.notify('系统设置已保存') })
}
async function testModel(target: 'text' | 'vision') {
  await act(async () => {
    await saveConfig()
    const result = await api<{ latency_ms: number }>('/settings/test-llm', { method: 'POST', body: { target } })
    store.notify('模型连通 · ' + result.latency_ms + ' ms')
    await load()
  })
}
async function saveRules() {
  if (!rules.value) return
  const nodes = countdown.value.split(/[,，]/).map(value => value.trim()).filter(Boolean).map(Number)
  if (nodes.some(number => !Number.isInteger(number) || number < 1 || number > 168)) throw new Error('倒计时节点须为 1 到 168 之间的整小时')
  rules.value = await api<NotificationRules>('/notification-rules', { method: 'PUT', body: {
    ...rules.value, countdown_hours: nodes, quiet_hours_start: rules.value.quiet_hours_start || null,
    quiet_hours_end: rules.value.quiet_hours_end || null, fallback_channel: rules.value.fallback_channel || null,
  } })
  countdown.value = rules.value.countdown_hours.join(', ')
}
async function storeRules() {
  await act(async () => { await saveRules(); store.notify('推送规则已保存') })
}
async function testNotify(channel?: NotifyChannel) {
  await act(async () => {
    await saveConfig()
    await saveRules()
    const result = await api<{ status: string; last_error: string | null }>('/settings/test-notify', { method: 'POST', body: { channel } })
    await load()
    if (result.status === 'failed') throw new Error(result.last_error || '推送测试失败')
    store.notify('测试推送 · ' + (statusLabels[result.status] ?? result.status))
  })
}
async function rotate() {
  await act(async () => {
    const result = await api<{ url: string }>('/auth/ics-token/rotate', { method: 'POST' })
    icsUrl.value = result.url
    confirmRotate.value = false
    store.notify('已生成新的日历订阅链接')
  })
}
async function copy(text: string) {
  try { await navigator.clipboard.writeText(text); store.notify('已复制') }
  catch { store.notify('复制失败，可选择文本手动复制') }
}
async function changePassword() {
  await act(async () => {
    await api('/auth/change-password', { method: 'POST', body: {
      current_password: currentPassword.value, new_password: newPassword.value,
    } })
    currentPassword.value = newPassword.value = ''
    store.notify('密码已修改，其他会话已退出')
  })
}
</script>

<template>
  <header class="page-header"><div><h1>系统设置</h1><p>管理采集状态、AI 模型、推送与日历订阅。</p></div></header>
  <div v-if="error" class="error settings-error" role="alert">{{ error }}</div>
  <div class="settings-stack">
    <section class="panel setting-section">
      <div class="section-title"><Activity :size="20" /><h2>微信采集端</h2><span class="tag" :class="wechat?.health_status === 'online' ? 'green-tone' : 'neutral-tone'">{{ wechat ? statusLabels[wechat.health_status] : '读取中' }}</span></div>
      <div class="status-details">
        <div><small>最后心跳</small><strong>{{ displayDate(wechat?.last_heartbeat_at ?? null, zone) }}</strong></div>
        <div><small>最后收消息</small><strong>{{ displayDate(wechat?.last_message_at ?? null, zone) }}</strong></div>
      </div>
      <p v-if="wechat?.status_detail" class="muted">{{ wechat.status_detail }}</p>
      <div v-if="wechat?.health_status === 'waiting_qr_login'" class="form-stack">
        <label>通过 SSH 隧道扫码<input :value="ssh" readonly /></label>
        <div class="form-actions"><button class="button small" @click="copy(ssh)"><Copy :size="16" /> 复制命令</button><code>http://127.0.0.1:16080/vnc.html</code></div>
      </div>
      <details v-if="wechat?.health_events.length" class="setting-details">
        <summary>最近状态事件 <ChevronDown :size="16" /></summary>
        <ul class="log-list"><li v-for="event in wechat.health_events" :key="event.id"><span>{{ statusLabels[event.new_status] ?? event.new_status }} · {{ event.reason }}</span><small>{{ displayDate(event.created_at, zone) }}</small></li></ul>
      </details>
    </section>

    <section v-if="config" class="panel setting-section form-stack">
      <div class="section-title"><Sparkles :size="20" /><h2>AI 模型与脱敏</h2></div>
      <form class="form-stack" @submit.prevent="storeConfig">
        <ModelFields :profile="config.text_profile" title="文本模型" :disabled="busy" @test="testModel('text')" />
        <ModelFields :profile="config.vision_profile" title="视觉模型" :disabled="busy" @test="testModel('vision')" />
        <div class="form-grid">
          <label>自动接受阈值 <strong>{{ Math.round(config.auto_accept_threshold * 100) }}%</strong><input v-model.number="config.auto_accept_threshold" type="range" min="0" max="1" step=".01" /></label>
          <label>进入收件箱阈值 <strong>{{ Math.round(config.inbox_threshold * 100) }}%</strong><input v-model.number="config.inbox_threshold" type="range" min="0" max="1" step=".01" /></label>
        </div>
        <label class="check"><input v-model="config.enable_pii_redaction" type="checkbox" /> 对发往云端模型的文本进行脱敏</label>
        <label>自定义脱敏正则 <small>每行一条</small><textarea v-model="pii" rows="3" /></label>
        <button class="button primary" :disabled="busy">保存模型设置</button>
      </form>
    </section>

    <section v-if="rules && config" class="panel setting-section form-stack">
      <div class="section-title"><BellRing :size="20" /><h2>Muse 推送</h2></div>
      <form class="form-stack" @submit.prevent="storeConfig">
        <div class="form-grid">
          <label>Muse 投递模式<select v-model="config.muse_push_mode"><option value="webhook">Webhook</option><option value="outbox_file">共享文件</option><option value="both">Webhook + 共享文件</option></select></label>
          <label>Muse Webhook 地址<input v-model="config.muse_webhook_url" type="url" /></label>
          <label>Webhook 签名密钥<input v-model="config.muse_webhook_secret" type="password" autocomplete="off" /></label>
          <label>备用 Webhook 地址<input v-model="config.fallback_webhook_url" type="url" /></label>
        </div>
        <details class="setting-details"><summary>SMTP 邮件配置 <ChevronDown :size="16" /></summary><div class="form-grid">
          <label>服务器<input v-model="config.smtp.host" /></label><label>端口<input v-model.number="config.smtp.port" type="number" min="1" max="65535" /></label>
          <label>用户名<input v-model="config.smtp.username" /></label><label>密码<input v-model="config.smtp.password" type="password" autocomplete="off" /></label>
          <label>发件地址<input v-model="config.smtp.sender" type="email" /></label><label>收件地址<input v-model="config.smtp.recipient" type="email" /></label>
          <label>连接加密<select v-model="config.smtp.security"><option value="starttls">STARTTLS</option><option value="tls">TLS</option><option value="plain">明文</option></select></label>
        </div></details>
        <button class="button primary" :disabled="busy">保存推送通道</button>
      </form>
      <form class="form-stack split-section" @submit.prevent="storeRules">
        <div class="form-grid">
          <label>早报 Cron<input v-model="rules.morning_digest_cron" required /></label>
          <label>晚报 Cron<input v-model="rules.evening_digest_cron" required /></label>
          <label>紧急截止阈值（小时）<input v-model.number="rules.urgent_ddl_hours" type="number" min="1" max="168" required /></label>
          <label>倒计时节点（小时）<input v-model="countdown" placeholder="24, 2" /></label>
          <label>静默开始<input v-model="rules.quiet_hours_start" type="time" /></label>
          <label>静默结束<input v-model="rules.quiet_hours_end" type="time" /></label>
          <label>主通道<select v-model="rules.primary_channel"><option v-for="(label, key) in channels" :key="key" :value="key">{{ label }}</option></select></label>
          <label>备用通道<select v-model="rules.fallback_channel"><option :value="null">无</option><option v-for="(label, key) in channels" :key="key" :value="key">{{ label }}</option></select></label>
        </div>
        <label class="check"><input v-model="rules.digest_include_inbox" type="checkbox" /> 日报包含待确认数量</label>
        <div class="form-actions">
          <button class="button primary" :disabled="busy">保存日程</button>
          <button class="button" type="button" :disabled="busy" @click="testNotify()">测试主通道</button>
          <button v-if="rules.fallback_channel" class="button" type="button" :disabled="busy" @click="testNotify(rules.fallback_channel ?? undefined)">测试备用通道</button>
        </div>
      </form>
      <details v-if="sentLogs?.items.length" class="setting-details">
        <summary>最近推送日志 <ChevronDown :size="16" /></summary>
        <ul class="log-list"><li v-for="log in sentLogs.items" :key="log.id"><span>{{ log.title }} · {{ statusLabels[log.status] ?? log.status }}<small v-if="log.last_error">{{ log.last_error }}</small></span><small>{{ displayDate(log.created_at, zone) }}</small></li></ul>
      </details>
    </section>

    <section v-if="config" class="panel setting-section form-stack">
      <div class="section-title"><CalendarDays :size="20" /><h2>日历订阅</h2></div>
      <p class="muted">生成后可添加至日历应用。重置后，旧链接会立即失效。</p>
      <div v-if="confirmRotate" class="form-actions">
        <button class="button primary" :disabled="busy" @click="rotate">确认生成新链接</button>
        <button class="button" @click="confirmRotate = false">取消</button>
      </div>
      <button v-else class="button" @click="confirmRotate = true">生成 / 重置订阅链接</button>
      <label v-if="icsUrl">订阅地址<input :value="icsUrl" readonly /></label>
      <button v-if="icsUrl" class="button small" @click="copy(icsUrl)"><Copy :size="16" /> 复制链接</button>
    </section>

    <section v-if="config" class="panel setting-section form-stack">
      <div class="section-title"><Database :size="20" /><h2>留存与运维</h2></div>
      <form class="form-grid" @submit.prevent="storeConfig">
        <label>原始消息留存（天）<input v-model.number="config.retention_days" type="number" min="1" max="365" required /></label>
        <button class="button" :disabled="busy">保存留存</button>
      </form>
      <div class="status-details">
        <div><small>近 7 天 Token</small><strong>{{ ((logs?.prompt_tokens ?? 0) + (logs?.completion_tokens ?? 0)).toLocaleString('zh-CN') }}</strong></div>
        <div><small>最近热备</small><strong>{{ config.latest_backup?.match(/\d{8}/)?.[0]?.replace(/(\d{4})(\d{2})(\d{2})/, '$1-$2-$3') ?? '暂无' }}</strong></div>
      </div>
      <details v-if="logs?.items.length" class="setting-details">
        <summary>最近模型调用 <ChevronDown :size="16" /></summary>
        <ul class="log-list"><li v-for="log in logs.items" :key="log.id"><span>{{ log.model_name }} · {{ statusLabels[log.status] ?? log.status }} · {{ log.latency_ms }} ms</span><small>{{ displayDate(log.created_at, zone) }}</small></li></ul>
      </details>
    </section>

    <section class="panel setting-section form-stack">
      <div class="section-title"><Shield :size="20" /><h2>账户安全</h2></div>
      <form class="form-stack" @submit.prevent="changePassword">
        <div class="form-grid"><label>当前密码<input v-model="currentPassword" type="password" autocomplete="current-password" required /></label><label>新密码<input v-model="newPassword" type="password" minlength="12" autocomplete="new-password" required /></label></div>
        <div class="form-actions">
          <button class="button primary" :disabled="busy"><KeyRound :size="16" />修改密码</button>
          <button class="button" type="button" :disabled="busy" @click="act(() => store.logout())">退出登录</button>
          <button class="button" type="button" :disabled="busy" @click="act(() => store.logout(true))">退出所有设备</button>
        </div>
      </form>
    </section>
  </div>
</template>
