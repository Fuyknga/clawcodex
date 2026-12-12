import type { TaskTrace, ToolTrace, TraceHistory } from '../gatewayTypes.js'

export const labels: Record<string, string> = {
  after_write: 'Processing file changes',
  approval: 'Waiting for your approval',
  autofix: 'Checking auto-fix',
  execution: 'Executing',
  failure_hooks: 'Running error hooks',
  finished: 'Waiting for result delivery',
  git: 'Checking Git paths',
  permission: 'Checking permissions',
  post_hooks: 'Running post-tool hooks',
  pre_hooks: 'Running pre-tool hooks',
  result: 'Preparing result',
  validation: 'Validating input'
}

export const duration = (ms: number) => (ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`)

const share = (part: number, total: number) => `${Number(((part / total) * 100).toFixed(1))}%`
const phaseName = (key: string) => (key === 'execution' ? 'Tool body' : labels[key] ?? key)

function rankedPhases(phases: Record<string, number>) {
  return Object.entries(phases)
    .filter(([, ms]) => ms > 0)
    .sort((a, b) => b[1] - a[1])
}

export function formatToolTrace(trace: ToolTrace, timeline = false) {
  const exec = trace.execution_ms === null ? 'not executed' : `${duration(trace.execution_ms)} in tool`
  const state = trace.file_written ? ' · file written' : ''
  const failure = trace.failed_phase ? ` (${phaseName(trace.failed_phase)})` : ''
  const parts = rankedPhases(trace.phase_ms)
    .filter(([phase, ms]) => phase !== 'execution' || ms !== trace.execution_ms)
    .map(([phase, ms]) => {
      const pct = phase === 'approval' && trace.elapsed_ms > 0 ? ` (${share(ms, trace.elapsed_ms)})` : ''

      return `${phaseName(phase)} ${duration(ms)}${pct}`
    })
  const task = timeline && trace.offset_ms !== undefined
    ? `+${duration(trace.offset_ms)}  `
    : trace.task_id ? `#${trace.task_id}  ` : ''
  const target = trace.target ? ` · ${trace.target}` : ''
  const id = trace.tool_use_id.length > 10 ? '…' + trace.tool_use_id.slice(-6) : trace.tool_use_id
  const title = `${task}${trace.tool_name}${target} [${id}] · ${trace.status}${failure}${state}`

  return [title, `  ${duration(trace.elapsed_ms)} total · ${exec}`, parts.length ? '  ' + parts.join(' · ') : '']
    .filter(Boolean)
    .join('\n')
}

function callCount(task: TaskTrace) {
  return Object.values(task.counts).reduce((n, count) => n + count, 0)
}

function formatTask(task: TaskTrace, compact = false) {
  const count = callCount(task)
  const ok = task.counts.success ?? 0
  const outcome = task.status === 'success' ? 'turn completed' : task.status
  const reason = task.stop_reason && task.stop_reason !== 'completed' ? ` (${task.stop_reason})` : ''
  const header = `Task #${task.task_id} · ${outcome}${reason} · ${duration(task.duration_ms)} elapsed`

  if (!count) {
    return `${header} · no recorded calls`
  }

  const issues = Object.entries(task.counts)
    .filter(([key, n]) => key !== 'success' && n > 0)
    .map(([key, n]) => `${key} ${n}`)
  const calls = [`${ok}/${count} calls succeeded (${share(ok, count)})`, ...issues].join(' · ')
  const longest = task.longest_call
  const detail = longest
    ? `Longest call · ${longest.tool_name} ${longest.target ?? ''} ${duration(longest.elapsed_ms)}`
    : ''

  if (compact) {
    return [header, calls, detail].filter(Boolean).join('\n  ')
  }

  const outside = duration(Math.max(0, task.duration_ms - task.tool_wall_ms))
  const coverage = `${duration(task.tool_wall_ms)} with tools · ${outside} outside tools`
  const execution = `${duration(task.execution_ms)} execution sum`
  const lines = [header, `  ${calls}`, `  ${coverage} · ${execution}`]
  if (detail && count > 1) {
    lines.push('  ' + detail)
  }
  const phases = rankedPhases(task.phase_ms)
  const top = phases[0]

  if (top) {
    const total = phases.reduce((n, [, ms]) => n + ms, 0)
    const [phase, ms] = top
    lines.push(`  Top stage · ${phaseName(phase)} ${duration(ms)} (${share(ms, total)} of summed call time)`)
  }

  return lines.join('\n')
}

export type TraceQuery = { limit: number; task_id?: number; view?: 'task' | 'tasks' }

export function parseTraceQuery(arg: string): null | TraceQuery {
  const input = arg.trim().toLowerCase()

  if (!input || /^\d+$/.test(input)) {
    return { limit: Math.min(200, Math.max(1, Number(input) || 10)) }
  }

  if (input === 'tasks') {
    return { limit: 50, view: 'tasks' }
  }

  const task = /^task(?:\s+#?([1-9]\d*))?$/.exec(input)

  if (!task) {
    return null
  }

  return { limit: 200, ...(task[1] && { task_id: Number(task[1]) }), view: 'task' }
}

export function formatTraceHistory({ tasks = [], traces }: TraceHistory, query: TraceQuery) {
  if (query.view === 'tasks') {
    return tasks.length
      ? ['Open a task with /trace task <number>', ...[...tasks].reverse().map(t => formatTask(t, true))].join('\n\n')
      : 'No task summaries yet. Use /trace to inspect older calls.'
  }

  const latest = tasks.at(-1)
  const lines = latest ? [formatTask(latest)] : []

  if (query.view === 'task') {
    if (!latest) {
      return 'No matching task summary. Use /trace tasks to list available tasks.'
    }

    if (traces.length < callCount(latest)) {
      lines.push(`Showing ${traces.length} of ${callCount(latest)} calls. Older details have expired.`)
    }

    if (traces.length) {
      const timeline = [...traces].sort((a, b) => (a.offset_ms ?? 0) - (b.offset_ms ?? 0))
      lines.push('Timeline · relative to task start', ...timeline.map(row => formatToolTrace(row, true)))
    }

    return lines.join('\n\n')
  } else if (traces.length) {
    lines.push(`Recent calls · ${traces.length} in completion order`)
  }

  return [...lines, ...traces.map(row => formatToolTrace(row))].join('\n\n') || 'No recorded tool calls in this session.'
}
