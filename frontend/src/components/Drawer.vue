
<script setup lang="ts">
import { X } from 'lucide-vue-next'
import { onMounted, ref } from 'vue'

defineProps<{ title: string }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
onMounted(() => dialog.value?.showModal())
</script>

<template>
  <dialog ref="dialog" class="drawer" aria-labelledby="drawer-title" @cancel.prevent="emit('close')">
    <div class="drawer-head">
      <h2 id="drawer-title">{{ title }}</h2>
      <button class="icon-button" type="button" aria-label="关闭" @click="emit('close')"><X :size="23" /></button>
    </div>
    <slot />
  </dialog>
</template>
