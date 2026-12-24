<script setup lang="ts">
import AppSelect from './ui/AppSelect.vue'
import { computed, ref } from 'vue'
import { ArrowUpRight, ArrowDownRight, Info } from 'lucide-vue-next'
import { type Round, score } from './model'
const props = defineProps<{ rounds: Round[] }>()
const count = ref(16)
const data = computed(() => props.rounds.slice(0, count.value).reverse())
const focus = ref<number>()
const current = computed(() => data.value[focus.value ?? -1] ?? props.rounds[0])
const diff = computed(
  () =>
    current.value.replay_score -
    (props.rounds.find((r) => r.number === current.value.number - 1)?.replay_score ??
      current.value.replay_score),
)
const graph = computed(() => {
  const values = data.value.map((r) => r.replay_score)
  const min = Math.floor(Math.min(...values) * 10 - 1)
  const step = Math.max(1, Math.ceil((Math.max(...values) * 10 + 1 - min) / 4))
  const points = values.map((v, i) => ({
    x: values.length === 1 ? 50 : (i / (values.length - 1)) * 100,
    y: 100 - ((v * 10 - min) * 25) / step,
  }))
  const line = points.map(({ x, y }, i) => (i ? 'L ' + x + ' ' + y : 'M ' + x + ' ' + y)).join(' ')
  return { points, line, ticks: [4, 3, 2, 1, 0].map((i) => ((min + i * step) / 10).toFixed(1)) }
})
const labels = computed(() =>
  Array.from(new Set([0, 0.25, 0.5, 0.75, 1].map((v) => Math.round(v * (data.value.length - 1))))),
)
</script>
<template>
  <article class="panel chart">
    <div class="section-head">
      <h2>回放评分</h2>
      <span
        title="在截至该轮的全部历史树上，按五档预算比较质量与成本，并扣除串行开销。各轮的回放池不同。"
        class="hint"
        ><Info :size="15"
      /></span>
      <AppSelect
        class="push"
        v-model="count"
        @change="focus = undefined"
        label="趋势范围"
        :options="[8, 16, 32].map((n) => ({ value: n, label: '近 ' + n + ' 轮' }))"
      />
    </div>
    <div class="readout">
      <strong>{{ score(current.replay_score) }}</strong>
      <span v-if="current.number > 1" :class="diff >= 0 ? 'positive' : 'negative'">
        <component :is="diff >= 0 ? ArrowUpRight : ArrowDownRight" :size="15" />{{ score(Math.abs(diff)) }}
      </span>
      <small>{{
        focus == null ? (current.number > 1 ? '较上一轮' : '第 1 轮') : '第 ' + current.number + ' 轮'
      }}</small>
    </div>
    <div class="plot" @mouseleave="focus = undefined">
      <div v-for="(tick, i) in graph.ticks" :key="tick" class="gridline" :style="{ top: i * 25 + '%' }">
        <span>{{ tick }}</span>
      </div>
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" width="100%" height="100%">
        <defs>
          <linearGradient id="area" x1="0" x2="0" y1="0" y2="1">
            <stop stop-color="var(--brand)" stop-opacity=".24" />
            <stop offset="1" stop-color="var(--brand)" stop-opacity=".015" />
          </linearGradient>
        </defs>
        <path v-if="data.length > 1" :d="graph.line + ' L 100 100 L 0 100 Z'" fill="url(#area)" />
        <path
          :d="graph.line"
          fill="none"
          vector-effect="non-scaling-stroke"
          stroke-width="2.6"
          stroke="var(--brand)"
          stroke-linejoin="round"
        />
      </svg>
      <button
        v-for="(p, i) of graph.points"
        :key="i"
        :style="{ left: p.x + '%', top: p.y + '%', width: Math.min(12, 100 / data.length) + '%' }"
        :aria-label="'第 ' + data[i].number + ' 轮 ' + score(data[i].replay_score)"
        @focus="focus = i"
        @blur="focus = undefined"
        @mouseenter="focus = i"
      >
        <i v-if="(focus ?? data.length - 1) === i" />
      </button>
      <span v-for="i in labels" class="tick" :style="{ left: graph.points[i].x + '%' }"
        >#{{ data[i].number }}</span
      >
    </div>
  </article>
</template>
<style scoped>
.chart {
  overflow: hidden;
}
.hint {
  display: flex;
  color: var(--muted);
  cursor: help;
}
.readout {
  display: flex;
  align-items: baseline;
  gap: 9px;
  margin: 8px 22px 0;
}
strong {
  font-size: 34px;
  font-weight: 630;
  letter-spacing: -1.3px;
}
.readout span {
  display: inline-flex;
  align-items: center;
  font-size: 13px;
  font-weight: 600;
}
small {
  font-size: 12px;
  color: var(--muted);
}
.plot {
  height: 202px;
  margin: 28px 36px 0 53px;
  position: relative;
  color: var(--muted);
  font-size: 11px;
}
.gridline {
  position: absolute;
  width: 100%;
  border-top: 1px dashed var(--line);
}
.gridline span {
  position: absolute;
  white-space: nowrap;
  right: calc(100% + 12px);
  transform: translateY(-55%);
}
.plot svg {
  position: relative;
  overflow: visible;
}
.tick {
  position: absolute;
  top: calc(100% + 15px);
  transform: translateX(-50%);
}
.plot button {
  position: absolute;
  transform: translate(-50%, -50%);
  height: 60px;
  display: grid;
  place-items: center;
  padding: 0;
  background: transparent;
}
.plot i {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: var(--brand);
  border: 2px solid var(--surface);
  box-shadow: 0 0 0 4px rgb(var(--brand-rgb) / 14%);
}
@media (max-width: 950px) {
  .plot {
    height: 165px;
    margin-bottom: 50px;
  }
}
</style>
