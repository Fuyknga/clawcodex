import { describe, expect, it } from 'vitest'

import { formatToolTrace, formatTraceHistory, parseTraceQuery } from '../domain/toolTrace.js'
import type { TaskTrace, ToolTrace } from '../gatewayTypes.js'

const bash: ToolTrace = {
  elapsed_ms: 96635,
  execution_ms: 15915,
  file_written: false,
  phase_ms: { approval: 80717, execution: 15915, permission: 3 },
  status: 'success',
  target: 'python -m pytest',
  tool_name: 'Bash',
  tool_use_id: 'call_00_xY523MCm4DvHnaA8mOnM3670'
}

const task: TaskTrace = {
  counts: { denied: 1, error: 1, success: 2 },
  duration_ms: 3000,
  execution_ms: 3900,
  phase_ms: { approval: 100, execution: 3900 },
  status: 'success',
  task_id: 3,
  tool_wall_ms: 2000
}

describe('task traces', () => {
  it('preserves count syntax and handles task selectors without ambiguous partial matches', () => {
    expect(parseTraceQuery('')).toEqual({ limit: 10 })
    expect(parseTraceQuery('999')).toEqual({ limit: 200 })
    expect(parseTraceQuery('tasks')).toEqual({ limit: 50, view: 'tasks' })
    expect(parseTraceQuery('task')).toEqual({ limit: 200, view: 'task' })
    expect(parseTraceQuery(' task #3 ')).toEqual({ limit: 200, task_id: 3, view: 'task' })
    expect(parseTraceQuery('task 3')).toEqual(parseTraceQuery('task #3'))
    expect(parseTraceQuery('task -1')).toBeNull()
    expect(parseTraceQuery('4oops')).toBeNull()
  })

  it('shows the approval share of the 96.6s call without repeating the command or full ID', () => {
    const view = formatToolTrace(bash)

    expect(view).toContain('Bash · python -m pytest')
    expect(view).not.toContain(bash.tool_use_id)
    expect(view).toContain('96.6s total · 15.9s in tool')
    expect(view).toContain('approval 80.7s (83.5%)')
    expect(view).not.toContain('Tool body')
  })

  it('distinguishes tool failures, overlapping calls and the turn outcome', () => {
    const output = formatTraceHistory({ tasks: [task], traces: [] }, { limit: 200, view: 'task' })

    expect(output).toContain('Task #3 · turn completed')
    expect(output).toContain('2/4 calls succeeded (50%) · denied 1 · error 1')
    expect(output).toContain('2.0s with tools · 1.0s outside tools · 3.9s execution sum')
    expect(output).toContain('97.5% of summed call time')
    expect(output).toContain('Showing 0 of 4 calls')
  })

  it('supports legacy sessions without fabricating a task or duration', () => {
    const legacy = { traces: [bash] }
    const output = formatTraceHistory(legacy, { limit: 5 })

    expect(output).toContain('Recent calls')
    expect(output).not.toContain('Task #')
    expect(formatTraceHistory(legacy, { limit: 50, view: 'tasks' })).toContain('No task summaries')
  })

  it('orders the task timeline by start time without modifying the call history', () => {
    const traces = [{ ...bash, offset_ms: 150 }, { ...bash, offset_ms: 10 }]
    const output = formatTraceHistory({ tasks: [task], traces }, { limit: 200, view: 'task' })
    expect(output).toContain('+10ms  Bash')
    expect(output.indexOf('+10ms')).toBeLessThan(output.indexOf('+150ms'))
    expect(traces[0]?.offset_ms).toBe(150)
  })

  it('orders summaries newest first and avoids fictional rates for empty turns', () => {
    const empty = { ...task, counts: {}, status: 'cancelled', task_id: 4 }
    const output = formatTraceHistory({ tasks: [task, empty], traces: [] }, { limit: 50, view: 'tasks' })

    expect(output.indexOf('Task #4')).toBeLessThan(output.indexOf('Task #3'))
    expect(output).toContain('cancelled · 3.0s elapsed · no recorded calls')
    expect(output).not.toContain('NaN')
  })
})
