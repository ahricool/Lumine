<script setup lang="ts">
import { Terminal } from 'lucide-vue-next'
import { markdown } from './markdown'
import type { View } from './types'

defineProps<{ rows: View['results'] }>()
</script>

<template>
  <details v-for="row in rows" :key="row.id" open class="command-result">
    <summary>
      <Terminal :size="15" />
      <b>{{ row.command }}</b>
      <small>{{ row.time }}</small>
    </summary>
    <div
      v-if="row.command === '/context' || /^#{2,3} /m.test(row.content)"
      class="formatted"
      role="status"
      v-html="markdown(row)"
    ></div>
    <div v-else role="status">{{ row.content }}</div>
  </details>
</template>

<style scoped>
.command-result {
  margin: 12px 0;
  padding: 10px 14px;
  background: var(--subtle);
  border: 1px solid var(--line);
  border-radius: 12px;
}
summary {
  cursor: pointer;
  color: var(--brand);
}
summary > * {
  margin-left: 6px;
  vertical-align: middle;
}
.command-result div {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.7;
  margin-top: 8px;
  max-height: 40dvh;
  overflow: auto;
}
.command-result .formatted {
  white-space: normal;
}
.formatted :deep(:is(h2, h3)) {
  font-size: 1em;
  margin: 8px 0 4px;
}
.formatted :deep(:is(ul, p)) {
  margin: 4px 0;
}
.formatted :deep(ul) {
  padding-left: 20px;
}
.formatted :deep(table) {
  border-collapse: collapse;
}
.formatted :deep(:is(td, th)) {
  border: 1px solid var(--line);
  padding: 3px 8px;
}
</style>
