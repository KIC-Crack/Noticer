
<script setup lang="ts">
import type { ModelProfile } from '../api/types'

defineProps<{ profile: ModelProfile; title: string; disabled?: boolean }>()
const emit = defineEmits<{ test: [] }>()
</script>

<template>
  <fieldset class="fieldset form-stack">
    <legend>{{ title }}</legend>
    <div class="form-grid">
      <label>服务商<input v-model="profile.provider_name" maxlength="64" /></label>
      <label>模型名称<input v-model="profile.model" maxlength="128" /></label>
      <label>服务地址<input v-model="profile.base_url" type="url" placeholder="https://example.com/v1" /></label>
      <label>API 密钥<input v-model="profile.api_key" type="password" autocomplete="off" /></label>
      <label>超时（秒）<input v-model.number="profile.timeout_seconds" type="number" min="1" max="120" /></label>
      <label>最大输出 Token<input v-model.number="profile.max_tokens" type="number" min="64" max="16384" /></label>
      <label>温度<input v-model.number="profile.temperature" type="number" min="0" max="2" step=".1" /></label>
      <label class="check"><input v-model="profile.supports_json_object" type="checkbox" /> 使用 JSON 响应格式</label>
    </div>
    <button class="button small" type="button" :disabled="disabled" @click="emit('test')">保存并测试连通性</button>
  </fieldset>
</template>
