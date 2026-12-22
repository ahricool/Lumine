<script setup lang="ts">
import { computed } from 'vue'
import { Check, X, Star, Box } from 'lucide-vue-next'
import { type World, type Attempt, candidate, directions } from './model'

const props = defineProps<{ round: World }>()
defineEmits<{ select: [node?: Attempt] }>()
const best = computed(() => candidate(props.round))
const x = (d: number) => 9 + d * 27
const y = (b: number) => 50 + (b - 1) * 32
function path(n: Attempt) {
  const start = x(n.depth - 1)
  const a = n.depth === 1 ? 50 : y(n.branch)
  const b = y(n.branch)
  return (
    'M ' +
    start +
    ' ' +
    a +
    ' C ' +
    (start + 11) +
    ' ' +
    a +
    ' ' +
    (start + 8) +
    ' ' +
    b +
    ' ' +
    x(n.depth) +
    ' ' +
    b
  )
}
const highlight = (n: Attempt) => best.value && n.branch === best.value.branch && n.depth <= best.value.depth
</script>

<template>
  <div class="tree">
    <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
      <path
        v-for="node in round.nodes"
        :key="node.step"
        :d="path(node)"
        fill="none"
        vector-effect="non-scaling-stroke"
        stroke-width="1.8"
        :stroke="highlight(node) ? 'var(--brand)' : 'var(--tree-edge)'"
      />
    </svg>
    <button class="node root" @click="$emit('select')" title="查看任务">
      <span><Box :size="17" /></span><small>任务</small><b>#{{ round.number }}</b>
    </button>
    <button
      v-for="n in round.nodes"
      :key="n.step"
      :class="['node', n === best ? 'winner' : n.score > 0 ? 'passed' : 'rejected']"
      :style="{ left: x(n.depth) + '%', top: y(n.branch) + '%' }"
      :title="'#' + n.step + ' ' + n.feedback"
      @click="$emit('select', n)"
    >
      <small>{{ directions[n.branch] }}</small>
      <span
        ><Star v-if="n === best" :size="16" fill="currentColor" />
        <Check v-else-if="n.score > 0" :size="15" :stroke-width="3" />
        <X v-else :size="14" :stroke-width="2.8"
      /></span>
      <b>{{ n.score + ' 分' }}</b>
    </button>
  </div>
  <div class="legend">
    <span><i class="best-marker" />本轮最佳</span><span><i class="green" />得分</span
    ><span><i class="gray" />零分</span>
    <span class="push">{{ round.nodes.length }} 个探索节点</span>
  </div>
</template>

<style scoped>
.tree {
  position: relative;
  height: 292px;
  background:
    radial-gradient(var(--line) 0.85px, transparent 1px) 50% 50%/15px 15px,
    var(--page);
}
.tree > svg {
  position: absolute;
  width: 100%;
  height: 100%;
  left: 0;
  top: 0;
}
.node {
  position: absolute;
  transform: translate(-50%, -50%);
  display: grid;
  justify-items: center;
  width: 78px;
  padding: 0;
  gap: 5px;
  color: var(--body);
  font-size: 12px;
  background: none;
}
.node small {
  font-size: 11px;
  color: var(--muted);
  line-height: 16px;
}
.node b {
  font-size: 12px;
  line-height: 16px;
  font-weight: 600;
}
.node span {
  border-radius: 50%;
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  background: var(--secondary);
  color: var(--muted);
  border: 1px solid var(--control-line);
  transition: transform 0.16s;
}
.node:hover span {
  transform: scale(1.19);
}
.node.root {
  left: 9%;
  top: 50%;
}
.node.root span {
  background: #434862;
  color: white;
  border-color: #434862;
  width: 32px;
  height: 32px;
  grid-row: 2;
}
.node.passed span {
  background: var(--success-soft);
  color: var(--success);
  border-color: var(--mint);
}
.node.winner span {
  background: var(--brand);
  color: var(--on-brand);
  border-color: var(--surface);
  width: 31px;
  height: 31px;
  box-shadow:
    0 0 0 4px rgb(var(--brand-rgb) / 12%),
    0 0 18px rgb(var(--brand-rgb) / 30%);
}
.node.winner b,
.node.winner small {
  color: var(--brand);
  font-weight: 700;
}
.legend {
  display: flex;
  align-items: center;
  gap: 18px;
  margin: 0 21px;
  height: 46px;
  font-size: 12px;
  color: var(--muted);
}
.legend span {
  display: flex;
  align-items: center;
  gap: 6px;
}
.legend i {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.best-marker {
  background: var(--brand);
}
.green {
  background: #23bf94;
}
.gray {
  background: #c2c9d6;
}
@media (max-width: 560px) {
  .node {
    width: 56px;
  }
  .legend {
    gap: 10px;
    margin: 0 12px;
    font-size: 11px;
  }
  .node b,
  .node small {
    font-size: 10px;
  }
}
</style>
