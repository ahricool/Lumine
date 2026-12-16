export const directions = ['直接求解', '替代思路', '反思改进']
export const modes = { balanced: '均衡探索', greedy: '高分优先', depth: '纵深探索' }
export interface Policy {
  mode: keyof typeof modes
  first: number
  width: number
}
export interface Attempt {
  round: number
  step: number
  branch: number
  depth: number
  score: number
  truncated?: boolean
  model_score?: number
  answer: string
  feedback: string
  issues?: string[]
}
export interface Rank {
  policy: Policy
  score: number
  auc: number
  penalty: number
  scored: number
  sweep: { beta: number; total_budget: number; best: number; order: string[] }[]
}
export interface World {
  number: number
  policy: Policy
  nodes: Attempt[]
  selected?: number | null
  best?: Attempt | null
  pending?: Partial<Attempt>[]
}
export interface Round extends World {
  time: number
  next_policy: Policy
  replay_score: number
  previous_score: number
  rankings: Rank[]
  improved: boolean
  selected: number | null
  best: Attempt | null
}
export interface Entry {
  id: string
  title: string
  status: string
}
export interface Task extends Entry {
  compatible?: boolean
  goal: string
  criteria: string
  budget: number
  model: string
  max_chars?: number
  required?: string[]
  remaining: number
  stage: string
  calls: number
  error?: string
  history: Round[]
  world?: World
}
export function eligible(node?: Attempt | null) {
  return node?.truncated || node?.issues?.length ? undefined : node
}
export const candidate = (w: World) => eligible(w.selected ? w.nodes[w.selected - 1] : undefined)
export const bestBranch = (w: World) => {
  const node = candidate(w)
  return node ? directions[node.branch] : '—'
}
export const policyName = (p: Policy) =>
  modes[p.mode] + ' · ' + directions[p.first] + '优先 · 并行 ' + p.width
export const date = (t: number) => new Date(t * 1000).toLocaleString('sv-SE').slice(5)
export const score = (n: number) => n.toFixed(4)
