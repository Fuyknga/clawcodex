"""Deterministic turn timing, filtering, and session boundaries."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.agent.conversation import Conversation
from src.server import agent_server
from src.server.task_trace import TaskTrace, current_task_trace, restore_tool_traces
from src.utils.abort_controller import AbortError
from src.utils.tool_trace import ToolTrace


def test_parallel_coverage_includes_nested_and_disjoint_calls(monkeypatch):
    task = TaskTrace(1)
    # Intervals [20,80], [10,100], [90,120] and [140,160].
    times = iter((80, 100, 120, 160, 200))
    monkeypatch.setattr(task, "elapsed", lambda: next(times))
    for duration, status in [(60, "success"), (90, "success"), (30, "error"), (20, "denied")]:
        ran = status != "denied"
        task.record({
            "tool_name": "Read", "target": "worker.py",
            "status": status, "elapsed_ms": duration, "execution_ms": duration if ran else None,
            "phase_ms": {"execution" if ran else "approval": duration},
        })
    assert task.summary("success") == {
        "task_id": 1, "status": "success", "stop_reason": None, "duration_ms": 200,
        "tool_wall_ms": 130, "execution_ms": 180, "phase_ms": {"execution": 180, "approval": 20},
        "counts": {"success": 2, "error": 1, "denied": 1},
        "longest_call": {"tool_name": "Read", "target": "worker.py", "elapsed_ms": 90},
    }


def test_legacy_labels_require_unique_ids_and_do_not_undo_redaction():
    def entry(tid, path):
        return {"type": "tool_use", "name": "Read", "id": tid, "input": {"file_path": path}}

    msg = SimpleNamespace(role="assistant", content=[
        entry("1", "src/config.py"), entry("2", "a.md"), entry("2", "b.md"),
        entry("3", "/keys/token.json"), entry("4", "pre-rewrite.py"),
    ])
    rows = [
        {"tool_use_id": str(i), "tool_name": "Read", "phase_ms": {}}
        for i in range(1, 5)
    ]
    rows[-1]["approval_ms"] = 3
    restored = restore_tool_traces(rows, [msg])
    assert [r.get("target") for r in restored] == ["config.py", None, None, None]
    assert all("task_id" not in row for row in restored)


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_server, "_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr("src.coordinator.mode.coordinator_main_loop_registry", lambda r: r)
    sess = agent_server._AgentSession(
        "test", str(tmp_path), agent_server.AgentServerConfig(single_session=False), MagicMock(), MagicMock(),
    )
    sess._emit = MagicMock()
    sess.session = SimpleNamespace(conversation=Conversation())
    sess._fire_session_start_once = lambda: None
    sess._run_user_prompt_submit_hooks = lambda _: None
    sess._build_turn_pipeline_config = lambda _: None
    sess._record_knowledge = lambda: None
    return sess


def _query(sess, **params):
    asyncio.run(sess._handle_control_request({
        "request_id": "query", "request": {"subtype": "tool_traces", **params},
    }))
    return sess._emit.call_args.args[0]["response"]["response"]


def test_trace_numbers_survive_cancel_and_resume_and_exclude_ephemeral_turns(server, monkeypatch, tmp_path):
    outcomes = iter(["ok", "ok", "cancelled", "error", "ok", "max_turns"])

    async def fake_query(**kwargs):
        outcome = next(outcomes)
        trace = ToolTrace("reused-id", "Read", server._emit_tool_progress)
        with trace.track():
            trace.status = "error" if outcome == "error" else "success"
        if outcome == "cancelled":
            raise AbortError("interrupted")
        if outcome == "error":
            raise RuntimeError("private failure")
        return SimpleNamespace(
            num_turns=1, response_text="done", usage={},
            terminal=SimpleNamespace(reason="max_turns" if outcome == "max_turns" else "completed"),
        )

    monkeypatch.setattr("src.query.agent_loop_compat.run_query_as_agent_loop", fake_query)
    server._run_turn("private", btw=True)
    server._run_turn("notification", internal=True)
    assert _query(server) == {"tasks": [], "traces": []}
    for _ in range(4):
        server._run_turn("probe")
        assert current_task_trace.get() is None
    saved = json.loads((tmp_path / "test.json").read_text(encoding="utf-8"))
    assert [t["status"] for t in saved["task_traces"]] == ["cancelled", "error", "success", "error_max_turns"]
    assert "private" not in json.dumps(saved["task_traces"])
    assert saved["task_traces"][-1]["stop_reason"] == "max_turns"
    assert [t["task_id"] for t in saved["tool_traces"]] == [1, 2, 3, 4]
    asyncio.run(server._handle_control_request({"request_id": "clear", "request": {"subtype": "clear"}}))
    assert _query(server, view="tasks") == {"tasks": [], "traces": []}
    server._do_resume("restore", "test")
    assert _query(server, view="task", task_id=2) == {
        "tasks": saved["task_traces"][1:2], "traces": saved["tool_traces"][1:2],
    }
    assert _query(server, view="task")["traces"] == saved["tool_traces"][-1:]
    assert _query(server, view="task", task_id=7) == {"tasks": [], "traces": []}
    assert _query(server, view="tasks", limit=2)["tasks"] == saved["task_traces"][-2:]


def test_task_summary_retains_totals_after_call_eviction(server):
    task = TaskTrace(1)
    token = current_task_trace.set(task)
    try:
        for i in range(205):
            trace = ToolTrace(str(i), "Read", server._emit_tool_progress)
            with trace.track():
                trace.status = "success"
    finally:
        current_task_trace.reset(token)
    server._finish_trace(task, "success")
    history = _query(server, view="task")
    assert history["tasks"][0]["counts"] == {"success": 205}
    assert len(history["traces"]) == 200
    for number in range(2, 55):
        server._finish_trace(TaskTrace(number), "success")
    assert len(_query(server, view="tasks", limit=100)["tasks"]) == 50
    assert _query(server, view="task")["tasks"][0]["counts"] == {}
