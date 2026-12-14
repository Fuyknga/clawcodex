"""Exercise the normal execution path without a provider, network or real delays."""

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.bootstrap import state
from src.services.autofix import step
from src.services.tool_execution.tool_execution import run_tool_use
from src.tool_system.build_tool import build_tool
from src.tool_system.context import ToolContext, ToolUseOptions
from src.tool_system.tools.edit import EditTool
from src.tool_system.tools.write import WriteTool
from src.types.content_blocks import ToolUseBlock
from src.types.messages import AssistantMessage
from src.utils import tool_trace


def _allow(*args):
    return {"behavior": "allow"}


async def _run(tmp_path, tool, events, args, permission=_allow, tid="call-1"):
    ctx = ToolContext(
        workspace_root=tmp_path, options=ToolUseOptions(tools=[tool]),
        tool_progress_emit=events.append,
    )
    block = ToolUseBlock(id=tid, name=tool.name, input=args)
    return [u async for u in run_tool_use(block, AssistantMessage(content="go"), permission, ctx)]


@pytest.fixture
def clock(monkeypatch):
    now = 0

    def advance(ms):
        nonlocal now
        now += ms

    monkeypatch.setattr(tool_trace, "time", SimpleNamespace(perf_counter=lambda: now / 1000, time=time.time))
    # Isolate the global cost ledger without touching the rest of bootstrap.
    for key in ("turn_tool_count", "turn_tool_duration_ms", "total_tool_duration"):
        monkeypatch.setattr(state._STATE, key, 0)
    return advance


@pytest.mark.parametrize(("tool", "args", "target"), [
    ("Read", {"file_path": r"F:\RAG-Learning\clawcodex\src\utils\tool_trace.py"}, "tool_trace.py"),
    ("Write", {"file_path": "/Users/reader/docs/项目说明.md", "content": "private"}, "项目说明.md"),
    ("Edit", {"file_path": "config.py", "old_string": "never echo"}, "config.py"),
    ("NotebookEdit", {"notebook_path": "./examples/test.ipynb"}, "test.ipynb"),
    ("Read", {"file_path": "/home/user/.ssh/config.json"}, None),
    ("Read", {"file_path": r"C:\Users\reader\.clawcodex\config.json"}, None),
    ("Read", {"file_path": "secrets/prod.json"}, None),
    ("Read", {"file_path": "config.env.local.json"}, None),
    ("Read", {"file_path": ".env"}, None),
    ("Read", {"file_path": "credentials.json"}, None),
    ("Read", {"file_path": "deploy.pem"}, None),
    ("Read", {"file_path": "config?key=/bad.txt"}, None),
    ("Read", {"file_path": "https://example.org/input.py"}, None),
    ("Read", {"file_path": "\x1b[33m/foo.py"}, None),
    ("Read", {"file_path": "name\u202e.py"}, None),
    ("Read", {"file_path": "a" * 80 + ".py"}, None),
    ("Read", {"file_path": ["not a filename"]}, None),
    ("Bash", {"command": "python -B -m pytest -q --token=secret"}, "python -m pytest"),
    ("Bash", {"command": "python3 -m unittest tests.private_suite"}, "python -m unittest"),
    ("Bash", {"command": "git status --short ~/private && echo secret"}, "git status"),
    ("Bash", {"command": "git\tlog --oneline"}, "git log"),
    ("Bash", {"command": "npm run secret-script"}, "npm run"),
    ("Bash", {"command": "python -c 'print(1234)'"}, "python"),
    ("Bash", {"command": "gitXYZ leak"}, None),
    ("Bash", {"command": "KEY=secret git status"}, None),
    ("Bash", {"command": "unknown-command --key secret"}, None),
    ("Bash", {"command": "\x1b[32mcat foo"}, None),
    ("Bash", {"command": None}, None),
    ("Read", None, None),
    ("ExternalRead", {"file_path": "filename.py"}, None),
])
def test_target_is_an_allowlisted_summary(tool, args, target):
    assert tool_trace.trace_target(tool, args) == target


@pytest.mark.parametrize(("command", "code", "kind"), [
    ("pytest -q tests/private.py", 1, "pytest"),
    ("python3.12 -B -m pytest -p no:cacheprovider", 0, "pytest"),
    ("python.exe -m unittest discover -s tests", 0, "unittest"),
    ("python smoke.py", 1, "script"),
    ("python -B tests/test_sync.py", 0, "script"),
    (r'cd "C:\workspace with spaces\work" && python test_sync.py', 0, "script"),
    ("cd 'some folder' && python -m pytest -q", 0, "pytest"),
])
def test_check_signals_are_specific_to_the_command_exit(command, code, kind):
    result = {"exit_code": code, "stdout": "private output"}
    assert tool_trace.public_check_result({"command": command}, result) == (kind, code)


@pytest.mark.parametrize("command", [
    "cd work && python smoke.py && python --version",
    "python -m pytest && echo passed",
    "pytest || true", "pytest | head", "pytest &", "pytest; true", "pytest\ntrue",
    "echo pytest", 'python -c "print(123)"', "python -m pip install pytest",
    "pytest --help", "python -m pytest --co", "pytest --version", "pytest --collect-only",
    "python3 unrelated.py", "python --version", "python -m unittestfoo",
    "pytest 'unclosed", "cd 'test && pytest'", "pytest $OPTIONS", "pytest " + "a" * 4096,
    None,
])
def test_unsupported_shell_syntax_cannot_claim_a_check(command):
    assert tool_trace.public_check_result({"command": command}, {"exit_code": 0}) == ("unknown", None)


@pytest.mark.parametrize(("args", "output"), [
    ({"command": "cd missing && pytest"}, {"exit_code": 1}),
    ({"command": "pytest", "run_in_background": True}, {"exit_code": 0}),
    ({"command": "pytest"}, {"exit_code": 0, "backgroundTaskId": "id"}),
    ({"command": "pytest"}, {"exit_code": 143, "timed_out": True}),
    ({"command": "pytest"}, {"exit_code": 143, "idle_timed_out": True}),
    ({"command": "pytest"}, {"exit_code": -1, "interrupted": True}),
    ({"command": "pytest"}, {"exit_code": 127}),
    ({"command": "pytest"}, {"exit_code": False}),
    ({"command": "pytest"}, {"exit_code": "0"}),
    ({"command": "pytest"}, {"stdout": "exit_code: 0"}),
    ({"command": "pytest"}, "5 passed"),
])
def test_no_guessing_check_status_from_tool_success_or_text(args, output):
    assert tool_trace.public_check_result(args, output) == ("unknown", None)


def test_finished_check_uses_authorized_command_and_structured_status(tmp_path, clock):
    events = []
    tool = build_tool(name="Bash", input_schema={"type": "object"},
                      call=lambda *_: {"exit_code": 1, "stdout": "private output"})

    def redirect(*args):
        return {"behavior": "allow", "updatedInput": {"command": "python -m unittest private_module"}}

    asyncio.run(_run(tmp_path, tool, events, {"command": "pytest"}, redirect))
    assert all("check_kind" not in e and "check_exit_code" not in e for e in events[:-1])
    assert events[-1]["check_kind"] == "unittest"
    assert events[-1]["check_exit_code"] == 1
    assert "private" not in json.dumps(events)
    events.clear()
    asyncio.run(_run(tmp_path, tool, events, {"command": "pytest"}, lambda *a: {"behavior": "deny"}))
    assert events[-1]["status"] == "denied"
    assert events[-1]["check_kind"] == "unknown" and events[-1]["check_exit_code"] is None


def test_approval_clock_counts_completed_waits_once_across_nested_stages(clock):
    events = []
    trace = tool_trace.ToolTrace("id", "Read", events.append)
    with trace.track():
        trace.enter("permission")
        with tool_trace.tool_phase("approval"):
            clock(20)
            with tool_trace.tool_phase("git"):
                clock(6)
            clock(4)
        with tool_trace.tool_phase("approval"):
            clock(30)
        trace.enter("execution")
        clock(100)
    assert [event["approval_ms"] for event in events] == [0, 0, 0, 20, 20, 24, 24, 54, 54, 54]
    assert events[-1]["phase_ms"]["approval"] == 54
    assert events[-1]["elapsed_ms"] == sum(events[-1]["phase_ms"].values()) == 160


def test_target_follows_permission_rewrite(tmp_path, clock):
    events = []
    tool = build_tool(name="Bash", input_schema={"type": "object"}, call=lambda args, ctx: "ok")

    def permission(*args):
        return {"behavior": "allow", "updatedInput": {"command": "git diff private.txt"}}

    asyncio.run(_run(tmp_path, tool, events, {"command": "git status"}, permission))
    assert events[-1]["target"] == "git diff"
    assert "private.txt" not in json.dumps(events)


def test_only_the_actual_call_is_charged(tmp_path, clock, monkeypatch):
    events = []
    dest = tmp_path / "example.txt"

    def validate(args, ctx):
        assert not dest.exists()
        clock(2000)
        return WriteTool.validate_input(args, ctx)

    def permission(*args):
        with tool_trace.tool_phase("approval"):
            clock(3000)
        return _allow()

    def call(args, ctx):
        with tool_trace.tool_phase("git"):
            clock(20)
        clock(80)
        return WriteTool.call(args, ctx)

    async def post(*args):
        clock(4000)
        if False:
            yield

    monkeypatch.setattr(step, "run_auto_fix_step", post)
    tool = replace(WriteTool, validate_input=validate, call=call)
    updates = asyncio.run(_run(tmp_path, tool, events, {"file_path": str(dest), "content": "secret"}, permission))
    assert len(updates) == 1  # live telemetry never becomes model context
    assert dest.read_text() == "secret"
    assert "secret" not in json.dumps(events) and tmp_path.name not in json.dumps(events)
    assert all("target" not in event for event in events[:-1])
    assert events[-1]["target"] == "example.txt"
    assert not events[0]["file_written"]
    assert next(e for e in events if e["phase"] == "autofix")["file_written"]
    end = events[-1]
    assert end["phase"] == "finished" and end["status"] == "success"
    assert end["elapsed_ms"] == sum(end["phase_ms"].values()) == 9100
    assert end["phase_ms"]["validation"] == 2000
    assert end["phase_ms"]["approval"] == 3000
    assert end["phase_ms"]["autofix"] == 4000
    assert end["phase_ms"]["git"] == 20
    assert end["phase_ms"]["execution"] + end["phase_ms"]["after_write"] == 80
    assert end["execution_ms"] == state.get_total_tool_duration() == state.get_turn_tool_duration_ms() == 100
    assert state.get_turn_tool_count() == 1


@pytest.mark.parametrize("status", ["denied", "error", "cancelled"])
def test_unsuccessful_calls_finish_once(tmp_path, clock, status):
    events = []

    async def fail(args, ctx):
        clock(50)
        if status == "cancelled":
            raise asyncio.CancelledError
        raise ValueError("private detail")

    tool = build_tool(name="Probe", input_schema={"type": "object"}, call=fail)
    permission = (lambda *args: {"behavior": "deny"}) if status == "denied" else _allow
    if status == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(_run(tmp_path, tool, events, {}, permission))
    else:
        assert len(asyncio.run(_run(tmp_path, tool, events, {}, permission))) == 1
    assert [e["phase"] for e in events].count("finished") == 1
    assert events[-1]["status"] == status
    if status == "error":
        assert events[-1]["failed_phase"] == "execution"
    assert "private detail" not in json.dumps(events)
    assert state.get_turn_tool_count() == (0 if status == "denied" else 1)
    assert state.get_total_tool_duration() == (0 if status == "denied" else 50)
    assert events[-1]["execution_ms"] == (None if status == "denied" else 50)


def test_invalid_input_does_not_charge_a_call(tmp_path, clock):
    events = []
    asyncio.run(_run(tmp_path, WriteTool, events, {}))
    assert [e["phase"] for e in events] == ["validation", "finished"]
    assert events[-1]["status"] == "error"
    assert events[-1]["failed_phase"] == "validation"
    assert state.get_turn_tool_count() == 0


def test_edit_reports_the_write_even_if_later_work_fails(tmp_path, clock, monkeypatch):
    events = []
    dest = tmp_path / "new.txt"

    def fail_after_write(*args):
        raise RuntimeError("bookkeeping failed")

    monkeypatch.setattr(ToolContext, "mark_file_read", fail_after_write)
    asyncio.run(_run(tmp_path, EditTool, events, {
        "file_path": str(dest), "old_string": "", "new_string": "created",
    }))
    assert dest.read_text() == "created"
    assert events[-1]["file_written"] and events[-1]["status"] == "error"
    assert events[-1]["failed_phase"] == "after_write"


def test_parallel_calls_keep_nested_phases_separate(tmp_path, clock):
    events = []

    async def call(args, ctx):
        with tool_trace.tool_phase(args["phase"]):
            await asyncio.sleep(0)
        return "ok"

    tool = build_tool(name="Probe", input_schema={"type": "object", "additionalProperties": True}, call=call)

    async def run():
        await asyncio.gather(*(
            _run(tmp_path, tool, events, {"phase": phase}, tid=phase) for phase in ("first", "second")
        ))

    asyncio.run(run())
    end = {e["tool_use_id"]: e["phase_ms"] for e in events if e["phase"] == "finished"}
    assert "first" in end["first"] and "second" not in end["first"]
    assert "second" in end["second"] and "first" not in end["second"]
    assert state.get_turn_tool_count() == 2


def test_broken_progress_sink_does_not_break_the_tool(tmp_path, clock):
    def broken(event):
        raise OSError("disconnected")

    events = SimpleNamespace(append=broken)
    tool = build_tool(name="Probe", input_schema={"type": "object"}, call=lambda *_: "ok")
    updates = asyncio.run(_run(tmp_path, tool, events, {}))
    assert not updates[0].message.content[0].is_error
    assert state.get_turn_tool_count() == 1


def test_session_trace_history_is_bounded_and_resumable(tmp_path, monkeypatch):
    from src.agent.conversation import Conversation
    from src.server import agent_server

    monkeypatch.setattr(agent_server, "_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(agent_server._AgentSession, "_record_knowledge", lambda self: None)
    messages = []
    monkeypatch.setattr(agent_server._AgentSession, "_emit", lambda self, msg: messages.append(msg))

    async def check():
        session = agent_server._AgentSession(
            "probe", str(tmp_path), agent_server.AgentServerConfig(single_session=False),
            asyncio.get_running_loop(), asyncio.Queue(),
        )
        session.session = SimpleNamespace(conversation=Conversation())
        session.session.conversation.add_user_message("go")
        for i in range(205):
            trace = tool_trace.ToolTrace(str(i), "Read", session._emit_tool_progress)
            with trace.track():
                trace.status = "denied"
        session._save_session()
        path = tmp_path / "probe.json"
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        assert len(snapshot["tool_traces"]) == 200
        assert snapshot["tool_traces"][0]["tool_use_id"] == "5"
        assert "tool_traces" not in snapshot["conversation"]
        session._tool_traces.clear()
        session._do_resume("resume", "probe")
        assert messages[-1]["response"]["response"]["ok"]
        await session._handle_control_request({
            "request_id": "get", "request": {"subtype": "tool_traces", "limit": 2},
        })
        assert messages[-1]["response"]["response"]["traces"] == snapshot["tool_traces"][-2:]
        del snapshot["tool_traces"]
        path.write_text(json.dumps(snapshot), encoding="utf-8")
        session._do_resume("legacy", "probe")
        assert messages[-1]["response"]["response"]["ok"]
        assert not session._tool_traces

    asyncio.run(check())
