"""Aggregate one user turn without collecting its prompt or tool arguments."""

from __future__ import annotations

import time
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from src.utils.tool_trace import trace_target

# Bound by the agent worker only while running a foreground query. Sibling
# asyncio tasks inherit this value but keep their own ToolTrace instances.
current_task_trace: ContextVar[TaskTrace | None] = ContextVar("current_task_trace", default=None)


@dataclass
class TaskTrace:
    task_id: int | None  # internal and ephemeral turns have no persisted task
    started: float = field(default_factory=time.perf_counter)
    counts: Counter[str] = field(default_factory=Counter)
    phase_ms: Counter[str] = field(default_factory=Counter)
    execution_ms: int = 0
    spans: list[tuple[int, int]] = field(default_factory=list)
    longest_call: dict[str, Any] | None = None

    def elapsed(self) -> int:
        return round((time.perf_counter() - self.started) * 1000)

    def record(self, event: dict[str, Any]) -> int:
        """Use the same monotonic clock as ToolTrace, even if the wall clock changes."""
        end = self.elapsed()
        offset = max(0, end - event["elapsed_ms"])
        self.spans.append((offset, end))
        self.counts[event["status"]] += 1
        self.phase_ms.update(event["phase_ms"])
        self.execution_ms += event["execution_ms"] or 0
        if self.longest_call is None or event["elapsed_ms"] > self.longest_call["elapsed_ms"]:
            self.longest_call = {
                key: event[key] for key in ("tool_name", "target", "elapsed_ms") if key in event
            }
        return offset

    def summary(self, status: str, stop_reason: str | None = None) -> dict[str, Any]:
        # Include overlaps only once in wall time. Per-phase sums deliberately
        # count all work and must be compared with sum(phase_ms), not wall time.
        covered = right = 0
        for start, end in sorted(self.spans):
            covered += max(0, end - max(start, right))
            right = max(right, end)
        return {
            "task_id": self.task_id,
            "status": status,
            "stop_reason": stop_reason,
            "duration_ms": self.elapsed(),
            "tool_wall_ms": covered,
            "execution_ms": self.execution_ms,
            "phase_ms": dict(self.phase_ms),
            "counts": dict(self.counts),
            "longest_call": self.longest_call,
        }


def restore_tool_traces(rows: list, messages: list) -> list[dict]:
    """Add safe labels to old traces only when the conversation has a unique match."""
    traces = [
        row for row in rows
        if isinstance(row, dict) and isinstance(row.get("phase_ms"), dict)
        and isinstance(row.get("tool_name"), str) and isinstance(row.get("tool_use_id"), str)
    ]
    wanted = {
        (row["tool_name"], row["tool_use_id"])
        for row in traces
        if "target" not in row and "task_id" not in row and "approval_ms" not in row
    }
    if not wanted:
        return traces
    targets: dict[tuple[str, str], str | None] = {}
    for msg in messages:
        if msg.role != "assistant" or not isinstance(msg.content, list):
            continue
        for block in msg.content:
            if isinstance(block, dict):
                name, tid, args = block.get("name"), block.get("id"), block.get("input")
            else:
                name, tid, args = getattr(block, "name", None), getattr(block, "id", None), getattr(block, "input", None)
            if not isinstance(name, str) or not isinstance(tid, str) or (name, tid) not in wanted:
                continue
            key = (name, tid)
            targets[key] = None if key in targets else trace_target(name, args)
    for row in traces:
        if "target" not in row and "task_id" not in row and "approval_ms" not in row:
            target = targets.get((row["tool_name"], row["tool_use_id"]))
            if target:
                row["target"] = target
    return traces
