<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  LayoutDashboard,
  History,
  Layers,
  ChevronDown,
  ChevronRight,
  Play,
  RefreshCw,
  GitFork,
  BrainCircuit,
  Network,
  Maximize2,
  X,
  BookOpen,
  CircleAlert,
  Plus,
  Pause,
  Trophy,
  Copy,
  Target,
  Bot,
  Sparkles,
} from 'lucide-vue-next'
import Tree from './Tree.vue'
import Trend from './Trend.vue'
import logo from './logo.svg'
import {
  bestBranch,
  candidate,
  eligible,
  score,
  date,
  modes,
  directions,
  policyName,
  type Entry,
  type Task,
  type Attempt,
  type World,
} from './model'

const tabs = ['运行概览', '迭代记录', '回放池', '任务详情']
const entries = ref<Entry[]>([])
const model = ref('')
const configError = ref('')
const task = ref<Task>()
const id = ref('')
const tab = ref(0)
const error = ref('')
const online = ref(false)
const busy = ref(false)
const dialog = ref('')
const modal = ref<HTMLDialogElement>()
const detail = ref<World>()
const node = ref<Attempt>()
const selected = ref(0)
const rounds = ref(1)
const copied = ref(false)
const defaults = () => ({ title: '', goal: '', criteria: '', budget: 7, max_chars: '', keywords: '' })
const form = ref(defaults())
const history = computed(() => task.value?.history.slice().reverse() ?? [])
const latest = computed(() => history.value[0])
const best = computed(() => eligible(latest.value?.best))
const live = computed(() => task.value?.status === '运行中' || task.value?.status === '排队中')
const trees = computed(() => (task.value?.world ? [task.value.world, ...history.value] : history.value))
const world = computed(() => trees.value.find((r) => r.number === selected.value) ?? trees.value[0])
const pool = computed(() => history.value.find((r) => r.number === selected.value) ?? latest.value)
const stats = computed(() => [
  { label: '完成轮次', value: history.value.length, icon: RefreshCw, color: 'violet', unit: '轮' },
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
let loading = false
let revision = 0,
  timer: number
async function api(url: string, data?: object) {
  const res = await fetch('/api/tasks' + url, {
    method: data ? 'POST' : 'GET',
    headers: { 'X-Lumine': 'agent', 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
  if (!res.ok) {
    const message = (await res.json()).detail
    throw new Error(typeof message === 'string' ? message : '请求失败，请检查填写内容和服务状态。')
  }
  return res.json()
}
async function load() {
  loading = true
  const current = ++revision
  try {
    const list = await api('')
    if (current !== revision) return
    entries.value = list.tasks
    model.value = `${list.provider === 'codex' ? '宿主机 Codex' : '外部 API'} · ${list.model}`
    configError.value = list.config_error ?? ''
    if (!entries.value.some((t) => t.id === id.value)) id.value = entries.value[0]?.id ?? ''
    const state = id.value ? await api('/' + id.value) : undefined
    if (current !== revision) return
    task.value = state
    if (!online.value) error.value = ''
    online.value = true
  } catch (e) {
    if (current === revision) {
      error.value = String(e)
      online.value = false
    }
  } finally {
    if (current === revision) loading = false
  }
}
function navigate(i: number) {
  tab.value = i
  selected.value = 0
  window.scrollTo(0, 0)
}
function switchTask() {
  task.value = undefined
  navigate(0)
  error.value = ''
  localStorage.setItem('lumine.task', id.value)
  load()
}
async function act(action: 'create' | 'run' | 'pause') {
  if (busy.value) return
  busy.value = true
  error.value = ''
  revision++
  loading = false
  try {
    if (action === 'create') {
      const { keywords, max_chars, ...rest } = form.value
      const result = await api('', {
        ...rest,
        max_chars: Number(max_chars) || null,
        required: keywords
          .split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean),
      })
      id.value = result.id
      localStorage.setItem('lumine.task', id.value)
      form.value = defaults()
      task.value = result
      modal.value?.close()
      navigate(0)
    } else {
      task.value = await api('/' + id.value + '/' + action, action === 'run' ? { rounds: rounds.value } : {})
      navigate(0)
    }
    await load()
  } catch (e) {
    error.value = String(e)
  } finally {
    busy.value = false
  }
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
onMounted(() => {
  id.value = localStorage.getItem('lumine.task') ?? ''
  load()
  timer = window.setInterval(() => {
    if (!busy.value && !loading) load()
  }, 2000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <header>
    <div class="wrap bar">
      <button class="brand" @click="navigate(0)"><img :src="logo" alt="" />Lumine</button>
      <nav>
        <button
          v-for="(icon, i) in [LayoutDashboard, History, Layers, Target]"
          :class="{ active: tab === i }"
          @click="navigate(i)"
        >
          <component :is="icon" :size="16" />{{ tabs[i] }}
        </button>
      </nav>
      <div class="status push"><i :class="{ online }" />{{ online ? '服务在线' : '未连接' }}</div>
      <button class="help" @click="open('使用指南')" aria-label="使用指南"><BookOpen :size="18" /></button>
      <button class="btn new" @click="open('新建任务')" :disabled="busy"><Plus :size="16" />新建任务</button>
    </div>
  </header>
  <main class="wrap">
    <p v-if="configError" class="error"><CircleAlert :size="17" />{{ configError }}</p>
    <div v-if="error || task?.error" class="error">
      <CircleAlert :size="17" />{{ error || task?.error
      }}<button
        v-if="error"
        @click="
          error = '';
          load()
        "
      >
        刷新
      </button>
    </div>
    <template v-if="task">
      <p v-if="task.compatible === false" class="error">此任务的模型或评估版本无法与当前配置匹配。历史仍可查看，请新建任务继续探索。</p>
      <div class="titlebar">
        <div class="task-picker">
          <h1>{{ task.title }}</h1>
          <ChevronDown :size="19" />
          <select aria-label="切换任务" v-model="id" @change="switchTask" :disabled="busy">
            <option v-for="p of entries" :value="p.id">{{ p.title }} · {{ p.status }}</option>
          </select>
        </div>
        <span :class="['badge', { ok: task.status === '已完成', warn: task.status === '失败' }]"
          ><i />{{ task.status }}</span
        >
        <div class="actions push">
          <template v-if="live">
            <span class="inline accent"
              ><RefreshCw class="spin" :size="15" />{{ task.stage }} · 剩余 {{ task.remaining }} 轮</span
            >
            <button class="btn" @click="act('pause')" :disabled="busy"><Pause :size="15" />暂停</button>
          </template>
          <template v-else>
            <select :disabled="task.compatible === false" v-model.number="rounds" aria-label="运行轮数">
              <option v-for="i in 10" :value="i">{{ i }} 轮</option>
            </select>
            <button class="btn primary" @click="act('run')" :disabled="busy || !!configError || task.compatible === false">
              <Play fill="currentColor" :size="14" />{{ task.world ? '继续运行' : '开始运行' }}
            </button>
          </template>
        </div>
      </div>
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
              <select v-model.number="selected" aria-label="探索轮次">
                <option :value="0">最新 · 第 {{ trees[0].number }} 轮</option>
                <option v-for="r of trees" :value="r.number">第 {{ r.number }} 轮</option>
              </select>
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
            <p v-for="n in world.pending">
              {{ directions[n.branch!] }} · {{ n.answer ? '评估中' : '生成中' }}
            </p>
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
              <tr
                v-for="r of history.slice(0, tab ? undefined : 5)"
                :key="r.number"
                @click="open('探索树', r)"
              >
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
          <select class="push" v-if="latest" v-model.number="selected" aria-label="回放轮次">
            <option :value="0">最新 · 第 {{ latest.number }} 轮</option>
            <option v-for="r of history" :value="r.number">截至第 {{ r.number }} 轮</option>
          </select>
        </div>
        <template v-if="latest">
          <p>
            共 {{ pool.number }} 棵历史树，其中
            {{
              pool.rankings[0].scored
            }}
            棵有有效得分。每个版本在相同的历史树上按五档预算回放，比较答案质量、探索成本和并行效率。平分时保留较早的版本。
          </p>
          <p>
            下一轮采用　<b class="accent">{{ policyName(pool.next_policy) }}</b>
          </p>
          <details v-for="(entry, i) in pool.rankings">
            <summary>
              {{ i ? '改写 ' + i : '原策略' }}　{{ policyName(entry.policy) }}　<b>{{
                score(entry.score)
              }}</b>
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
    <section v-else-if="online" class="panel empty">
      <img :src="logo" width="54" alt="" />
      <h1>创建你的第一个任务</h1>
      <p>写下目标和验收标准，让 Lumine 探索多种答案，并从每一轮中学习。</p>
      <button class="btn primary" @click="open('新建任务')"><Plus :size="16" />新建任务</button>
    </section>
  </main>
  <dialog ref="modal" :class="{ wide: dialog === '探索树' }" @click.self="modal?.close()">
    <div class="pad">
      <div class="inline">
        <h2>{{ dialog }}{{ detail ? ' · 第 ' + detail.number + ' 轮' : '' }}</h2>
        <button class="push icon-btn" aria-label="关闭" @click="modal?.close()"><X :size="20" /></button>
      </div>
      <div v-if="error" class="error">{{ error }}</div>
      <form v-if="dialog === '新建任务'" @submit.prevent="act('create')">
        <p class="inline"><Bot :size="17" />{{ model }}</p>
        <p v-if="configError" class="error">{{ configError }}</p>
        <label
          >任务名称<input v-model.trim="form.title" required maxlength="60" placeholder="为任务起一个名字"
        /></label>
        <label
          >任务目标<textarea
            v-model.trim="form.goal"
            required
            maxlength="4000"
            rows="4"
            placeholder="希望 Agent 完成什么？提供必要的背景和输入。"
          />
        </label>
        <label
          >验收标准<textarea
            v-model.trim="form.criteria"
            required
            maxlength="1000"
            rows="3"
            placeholder="如何判断答案好坏？"
          />
        </label>
        <label
          >必含关键词（可选）<input
            v-model.trim="form.keywords"
            maxlength="410"
            placeholder="用逗号分隔，最多 10 个，每个最多 40 字符"
        /></label>
        <div class="inline">
          <label
            >字符上限（可选）<input
              type="number"
              min="1"
              max="4000"
              v-model="form.max_chars"
              placeholder="不限"
          /></label>
          <label
            >每轮探索节点<select v-model.number="form.budget">
              <option v-for="n in 7" :value="n + 2">{{ n + 2 }}</option>
            </select></label
          >
        </div>
        <p>创建后可选择运行轮数。每轮最多 {{ form.budget * 2 + 2 }} 次模型调用。</p>
        <button class="btn primary" :disabled="busy || !!configError">创建任务</button>
      </form>
      <template v-if="dialog === '使用指南'">
        <p>新建任务并设置验收标准。选择轮数后点击开始运行，关闭浏览器也会继续。点击任务名可切换任务。</p>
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
