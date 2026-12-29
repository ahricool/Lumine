<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import App from './App.vue'
import Login from './Login.vue'
import { account, auth } from './account'
import { clearDrafts } from './chat/draft'

clearDrafts()
watch(() => account.value?.uid, (_, previous) => {
  if (previous !== undefined) clearDrafts()
})

const ready = ref(false)
const error = ref('')
async function refresh() {
  error.value = ''
  try {
    const status = await auth('status')
    account.value = status.user
    if (ready.value && !status.loggedIn) {
      throw new Error('未能保存登录状态，请检查浏览器是否允许本站使用 Cookie。')
    }
    ready.value = true
  } catch (e) {
    if (ready.value) throw e
    ready.value = false
    error.value = '暂时无法连接 Lumine'
  }
}
onMounted(refresh)
</script>

<template>
  <App v-if="account" :key="account.uid" />
  <Login v-else-if="ready" :on-login="refresh" />
  <div v-else class="waiting">
    {{ error || '正在连接 Lumine…' }}
    <button v-if="error" class="link" @click="refresh">重试</button>
  </div>
</template>

<style scoped>
.waiting {
  min-height: 100dvh;
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: center;
  color: var(--muted);
}
</style>
