<script setup lang="ts">
import AppSelect from './ui/AppSelect.vue'
import { computed, ref } from 'vue'
import {
  History,
  Layers,
  ChevronRight,
  RefreshCw,
  GitFork,
  BrainCircuit,
  Network,
  Maximize2,
  X,
  BookOpen,
  Trophy,
  Copy,
  Target,
  Sparkles,
} from 'lucide-vue-next'
import Tree from './Tree.vue'
import Trend from './Trend.vue'
import {
  bestBranch,
  candidate,
  eligible,
  score,
  date,
  modes,
  directions,
  policyName,
  type Task,
  type Attempt,
  type World,
} from './model'

const tabs = ['运行概览', '迭代记录', '回放池', '任务详情']

const props = defineProps<{ current: Task }>()
const task = computed(() => props.current)
const tab = ref(0)
const error = ref('')
const dialog = ref('')
const modal = ref<HTMLDialogElement>()
const detail = ref<World>()
const node = ref<Attempt>()
const selected = ref(0)
const copied = ref(false)
const history = computed(() => task.value?.history.slice().reverse() ?? [])
const latest = computed(() => history.value[0])
const best = computed(() => eligible(latest.value?.best))
const live = computed(() => task.value?.status === '运行中' || task.value?.status === '排队中')
const trees = computed(() => (task.value?.world ? [task.value.world, ...history.value] : history.value))
const world = computed(() => trees.value.find((r) => r.number === selected.value) ?? trees.value[0])
const pool = computed(() => history.value.find((r) => r.number === selected.value) ?? latest.value)
const stats = computed(() => [
  { label: '完成轮次', value: history.value.length, icon: RefreshCw, color: 'highlight', unit: '轮' },
  {
    label: '探索节点',
    value: history.value.length * (task.value?.budget ?? 0) + (task.value?.world?.nodes.length ?? 0),
    icon: GitFork,
    color: 'blue',
    unit: '个',
  },
  { label: '最佳答案评分', value: best.value?.score ?? '—', icon: Trophy, color: 'mint', unit: '/ 100' },
  {
    label: '当前探索策略',
    value: modes[latest.value?.next_policy.mode ?? 'balanced'],
    icon: BrainCircuit,
    color: 'orange',
    unit: '',
  },
])
function navigate(i: number) {
  tab.value = i
  selected.value = 0
  window.scrollTo(0, 0)
}
function open(title: string, r?: World, n?: Attempt) {
  dialog.value = title
  detail.value = r
  node.value = n
  copied.value = false
  error.value = ''
  if (!modal.value?.open) modal.value?.showModal()
}
async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    copied.value = true
    window.setTimeout(() => (copied.value = false), 1800)
  } catch {
    error.value = '无法访问剪贴板，可手动选择文字复制。'
  }
}
</script>
<template>
  <div class="row subnav">
    <button v-for="(label, i) in tabs" :class="['btn', { primary: i === tab }]" @click="navigate(i)">
      {{ label }}
    </button>
    <button class="link push" @click="open('使用指南')"><BookOpen :size="16" />使用指南</button>
  </div>
  <template v-if="task">
    <template v-if="tab === 0">
      <div class="metrics">
        <div class="panel stat" v-for="s in stats">
          <span :class="['icon', s.color]"><component :is="s.icon" :size="22" /></span>
          <div>
            <small>{{ s.label }}</small>
            <div class="value">
              <strong :class="{ text: !s.unit }">{{ s.value }}</strong
              ><span>{{ s.unit }}</span>
            </div>
          </div>
        </div>
      </div>
      <article class="panel result">
        <div class="inline">
          <Sparkles class="accent" :size="18" />
          <h2>{{ best ? '当前最佳答案' : '任务目标' }}</h2>
          <span class="muted" v-if="best">第 {{ best.round }} 轮</span>
          <button v-if="best" class="link push" @click="open('答案详情', undefined, best)">
            查看详情<ChevronRight :size="15" />
          </button>
          <button v-else class="link push" @click="navigate(3)">验收标准<ChevronRight :size="15" /></button>
        </div>
        <p class="excerpt">{{ best?.answer ?? task.goal }}</p>
        <small v-if="latest && !best" class="negative">尚无通过全部规则的答案</small>
      </article>
      <div v-if="world" class="visuals">
        <article class="panel">
          <div class="section-head">
            <Network class="accent" :size="18" />
            <h2>探索树</h2>
            <AppSelect
              v-model="selected"
              label="探索轮次"
              :options="[
                { value: 0, label: '最新 · 第 ' + trees[0].number + ' 轮' },
                ...trees.map((r) => ({ value: r.number, label: '第 ' + r.number + ' 轮' })),
              ]"
            />
            <button class="push icon-btn" @click="open('探索树', world)" aria-label="放大探索树">
              <Maximize2 :size="16" />
            </button>
          </div>
          <Tree :round="world" @select="(n) => (n ? open('答案详情', world, n) : navigate(3))" />
        </article>
        <Trend v-if="latest" :rounds="history" />
        <article v-else class="panel pad">
          <h2>运行进度</h2>
          <p>{{ task.stage }} · 已评估 {{ world.nodes.length }} / {{ task.budget }} 个节点</p>
          <p v-for="n in world.pending">{{ directions[n.branch!] }} · {{ n.answer ? '评估中' : '生成中' }}</p>
          <p>首轮完成后，将在这里展示回放评分。</p>
        </article>
      </div>
    </template>
    <article v-if="tab <= 1" class="panel records">
      <div class="section-head">
        <History :size="18" class="accent" />
        <h2>{{ tab === 0 ? '最近迭代' : '迭代记录' }}</h2>
        <button class="link push" v-if="!tab" @click="navigate(1)">
          查看全部<ChevronRight :size="15" />
        </button>
      </div>
      <div class="table-wrap">
        <table v-if="history.length">
          <thead>
            <tr>
              <th>轮次</th>
              <th>完成时间</th>
              <th>探索策略</th>
              <th>最佳分支</th>
              <th>答案评分</th>
              <th>回放评分</th>
              <th>策略更新</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <tr v-for="r of history.slice(0, tab ? undefined : 5)" :key="r.number" @click="open('探索树', r)">
              <td>
                <button class="round">#{{ String(r.number).padStart(3, '0') }}</button>
              </td>
              <td class="muted">{{ date(r.time) }}</td>
              <td>{{ modes[r.policy.mode] }}</td>
              <td>{{ bestBranch(r) }}</td>
              <td>{{ candidate(r)?.score ?? '—' }}</td>
              <td>{{ score(r.replay_score) }}</td>
              <td>
                <span :class="['badge', { ok: r.replay_score > r.previous_score }]"
                  ><i />{{ r.replay_score > r.previous_score ? '已更新' : '沿用原策略' }}</span
                >
              </td>
              <td><ChevronRight :size="15" class="muted" /></td>
            </tr>
          </tbody>
        </table>
        <p v-else class="empty">
          {{
            live ? '正在探索，已完成的轮次会自动显示。' : '点击「开始运行」，让 Agent 自主探索和优化答案。'
          }}
        </p>
      </div>
    </article>
    <article v-if="tab === 2" class="panel pad">
      <div class="inline">
        <Layers class="accent" :size="20" />
        <h2>回放池</h2>
        <AppSelect
          class="push"
          v-if="latest"
          v-model="selected"
          label="回放轮次"
          :options="[
            { value: 0, label: '最新 · 第 ' + latest.number + ' 轮' },
            ...history.map((r) => ({ value: r.number, label: '截至第 ' + r.number + ' 轮' })),
          ]"
        />
      </div>
      <template v-if="latest">
        <p>
          共 {{ pool.number }} 棵历史树，其中
          {{ pool.rankings[0].scored }}
          棵有有效得分。每个版本在相同的历史树上按五档预算回放，比较答案质量、探索成本和并行效率。平分时保留较早的版本。
        </p>
        <p>
          下一轮采用　<b class="accent">{{ policyName(pool.next_policy) }}</b>
        </p>
        <details v-for="(entry, i) in pool.rankings">
          <summary>
            {{ i ? '改写 ' + i : '原策略' }}　{{ policyName(entry.policy) }}　<b>{{ score(entry.score) }}</b>
          </summary>
          <p>
            质量与成本曲线面积 {{ score(entry.auc) }}　串行比例 {{ score(entry.penalty) }}　以下展示第
            {{ pool.number }} 轮的回放路径，节点编号为分支和深度。
          </p>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>预算偏好</th>
                  <th>探索次数</th>
                  <th>最高分</th>
                  <th>访问顺序</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="s of entry.sweep">
                  <td>{{ s.beta }}</td>
                  <td>{{ s.total_budget }}</td>
                  <td>{{ s.best }}</td>
                  <td>{{ s.order.join(' → ') }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
      </template>
      <p v-else>完成首轮探索后可查看策略比较。</p>
    </article>
    <article v-if="tab === 3" class="panel pad">
      <div class="inline">
        <Target class="accent" :size="20" />
        <h2>任务详情</h2>
      </div>
      <dl>
        <dt>任务目标</dt>
        <dd>{{ task.goal }}</dd>
        <dt>验收标准</dt>
        <dd>{{ task.criteria }}</dd>
        <dt>字符上限</dt>
        <dd>{{ task.max_chars ?? '不限' }}</dd>
        <dt>必含关键词</dt>
        <dd>{{ task.required?.join('、') || '不限' }}</dd>
        <dt>模型</dt>
        <dd>{{ task.model }}</dd>
        <dt>探索预算</dt>
        <dd>每轮 {{ task.budget }} 个节点，每轮最多 {{ 2 * task.budget + 2 }} 次模型请求（不含重试）</dd>
        <dt>累计请求</dt>
        <dd>{{ task.calls }} 次</dd>
        <dt>状态</dt>
        <dd>{{ task.status }} · {{ task.stage }}</dd>
      </dl>
    </article>
  </template>
  <dialog ref="modal" :class="{ wide: dialog === '探索树' }" @click.self="modal?.close()">
    <div class="pad">
      <div class="inline">
        <h2>{{ dialog }}{{ detail ? ' · 第 ' + detail.number + ' 轮' : '' }}</h2>
        <button class="push icon-btn" aria-label="关闭" @click="modal?.close()"><X :size="20" /></button>
      </div>
      <div v-if="error" class="error">{{ error }}</div>
      <template v-if="dialog === '使用指南'">
        <p>新建任务并设置验收标准。选择轮数后点击开始运行，关闭浏览器也会继续。可从任务中心切换任务。</p>
        <h3>1　探索</h3>
        <p>
          Agent
          沿三条分支生成答案，模型依据验收标准评分，未通过关键词或字符限制的答案记为零分。点击节点可查看输出和反馈。
        </p>
        <h3>2　回放</h3>
        <p>
          每轮模型提出两版搜索策略。Lumine 用 DREAM-RSI
          在全部已完成的探索树上比较新旧策略，回放不会重新请求模型。
        </p>
        <h3>3　改进</h3>
        <p>
          得分最高的策略负责下一轮探索。历史最佳答案和反馈会传给下一轮。模型评分可能出错，重要内容请自行核实。
        </p>
      </template>
      <template v-if="dialog === '探索树' && detail">
        <p>{{ policyName(detail.policy) }}</p>
        <Tree :round="detail" @select="(n) => (n ? open('答案详情', detail, n) : modal?.close())" />
      </template>
      <template v-if="node">
        <p>{{ directions[node.branch] }} · 第 {{ node.step }} 次尝试 · 综合 {{ node.score }} 分</p>
        <div class="output">{{ node.answer }}</div>
        <h3 v-if="node.truncated">输出已截断，未请求模型评分</h3>
        <h3 v-else>模型评分 {{ node.model_score ?? node.score }} / 100</h3>
        <p
          v-if="!node.truncated && (task?.max_chars || task?.required?.length)"
          :class="node.issues?.length ? 'negative' : 'positive'"
        >
          规则检查 · {{ node.issues?.length ? '未通过' : '通过' }}
        </p>
        <p>{{ node.feedback }}</p>
        <button class="btn" @click="copy(node.answer)">
          <Copy :size="15" />{{ copied ? '已复制' : '复制答案' }}
        </button>
        <button v-if="detail" class="btn primary" @click="open('探索树', detail)">返回探索树</button>
      </template>
    </div>
  </dialog>
</template>
