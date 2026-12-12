import type { ActiveTool } from '../types.js'

import { duration, labels } from './toolTrace.js'

const SLOW_STAGE_MS = 10_000

export function liveToolStatus(tool: ActiveTool, now: number) {
  const stage = tool.stage

  if (!stage) {
    return { expand: false, slow: false, text: 'Running…' }
  }

  // The server timestamps each stage relative to the start of the call.
  // Only the time since receipt belongs to the current live stage.
  const age = Math.max(0, now - stage.receivedAt)
  const elapsed = stage.elapsed_ms + age
  const waiting = stage.phase === 'approval'
  const slow = !waiting && age >= SLOW_STAGE_MS
  const priorApprovalMs = stage.approval_ms ?? 0
  const parts = [`${slow ? '! ' : ''}${labels[stage.phase] ?? 'Running'} ${duration(age)}`]

  if (stage.file_written) {
    parts.push('file written')
  } else if (tool.name === 'Write' || tool.name === 'Edit') {
    parts.push('write unconfirmed')
  }

  if (priorApprovalMs > 0) {
    // During a second prompt the leading clock is for that prompt alone.
    parts.push(waiting ? `approval sum ${duration(priorApprovalMs + age)}` : `approval ${duration(priorApprovalMs)}`)
  }

  parts.push(`total ${duration(elapsed)}`)

  return {
    expand: waiting || stage.file_written || elapsed >= 1000,
    slow,
    text: parts.join(' · ')
  }
}
