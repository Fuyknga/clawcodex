"""Offline run lifecycle. No live provider, project writes or real user profile."""

import asyncio
import json
from unittest.mock import Mock

import pytest

from src.evaluation import agent, runner
from src.evaluation.cases import case_path, restore, snapshot
from src.evaluation.cli import main
from src.evaluation.history import history, history_text
from src.evaluation.snapshot import inspect_workspace


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWCODEX_EVAL_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("CLAWCODEX_CONFIG_DIR", str(tmp_path / "profile"))
    source = tmp_path / "source"
    source.mkdir()
    (source / "ticket.txt").write_bytes(b"private task text")
    (source / ".env").write_bytes(b"credential")
    (source / "answer.py").write_bytes(b"result = 0")
    check = tmp_path / "check.py"
    check.write_text("""\
from pathlib import Path
import unittest
from answer import result

class Checks(unittest.TestCase):
    def test_answer(self):
        Path("work/scratch").write_text("must not persist")
        self.assertEqual(result, 42, "private diagnostic")

    def test_task(self):
        self.assertTrue(Path("work/ticket.txt").exists())
""", encoding="utf-8")
    snapshot("task", source, check, provider="offline", model="fake", timeout=30)
    return source


def test_export_after_edits_is_frozen_and_never_overwrites(case, tmp_path):
    (case / "answer.py").write_bytes(b"changed")
    dest = tmp_path / "new folder"
    assert main(["restore", "task", "--to", str(dest)]) == 0
    assert {p.name for p in dest.iterdir()} == {"answer.py", "ticket.txt"}
    assert (dest / "answer.py").read_bytes() == b"result = 0"
    with pytest.raises(ValueError, match="new directory"):
        restore("task", case)
    with pytest.raises(ValueError, match="already exists"):
        snapshot("task", case, tmp_path / "check.py", provider="test", model="fake")
    assert (case / "answer.py").read_bytes() == b"changed"
    assert "2 files" in history_text("list")


@pytest.mark.parametrize("target", ["work/answer.py", "prompt.txt", "acceptance.py", "snapshot.json"])
def test_tampered_snapshot_never_executes_or_restores(case, tmp_path, target, monkeypatch):
    monkeypatch.setattr(runner, "run_agent", lambda *a: pytest.fail("must not invoke provider"))
    path = case_path("task") / target
    if target.endswith(".json"):
        data = json.loads(path.read_bytes())
        data["settings"]["max_turns"] = 123
        path.write_text(json.dumps(data))
    else:
        path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        runner.evaluate("task", agent=True)
    with pytest.raises(ValueError):
        restore("task", tmp_path / "export")
    assert not (tmp_path / "export").exists()


def test_cli_comparison_is_directional_and_does_not_leak_test_text(case, tmp_path, capsys):
    assert main(["verify", "task", "--label", "v1"]) == 1
    (case / "answer.py").write_bytes(b"result = 42")
    assert main(["verify", "task", "--workspace", str(case), "--label", "v2"]) == 0
    assert not (case / "scratch").exists()
    assert "private" not in capsys.readouterr().out
    assert main(["compare", "task", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    old, new = data["runs"]
    assert old["artifact_sha256"] != new["artifact_sha256"]
    assert new["changed"] == ["answer.py"]
    assert data["passed_delta"] == 1
    assert data["resolved"] == ["acceptance.Checks.test_answer"]
    assert not data["regressions"]
    assert main(["compare", "task", new["run_id"], old["run_id"]]) == 0
    reverse = capsys.readouterr().out
    assert "Regressions: acceptance.Checks.test_answer" in reverse
    assert "2/2 -> 1/2 (-1)" in reverse
    assert main(["compare", "task", new["run_id"], new["run_id"]]) == 2
    assert main(["show", "../task"]) == 2
    assert main(["show", "unknown"]) == 2
    assert "private" not in json.dumps(history("show", "task"))


def test_candidate_cannot_replace_verifier_or_change_test_identity(case, tmp_path):
    other = tmp_path / "different.py"
    other.write_text("""\
from answer import result
import unittest
class Different(unittest.TestCase):
    if result:
        def test_b(self): pass
    else:
        def test_a(self): self.fail()
""", encoding="utf-8")
    snapshot("dynamic", case, other, provider="test", model="fake")
    before = runner.evaluate("dynamic")
    (case / "answer.py").write_bytes(b"result = 1")
    (case / "acceptance.py").write_bytes(b"raise SystemExit(0)")
    after = runner.evaluate("dynamic", candidate=case)
    assert before["status"] == "fail" and after["status"] == "pass"
    assert not history("compare", "dynamic")["comparable"]


def test_successful_agent_is_not_an_acceptance_verdict(case, monkeypatch):
    initial = inspect_workspace(case)
    paths = []

    def attempt(work, prompt, settings):
        assert prompt == "private task text"
        assert settings["permission_mode"] == "default"
        assert not list(work.parent.rglob("acceptance.py"))
        assert inspect_workspace(work) == initial
        paths.append(work)
        if len(paths) == 2:
            (work / "answer.py").write_bytes(b"result = 42")
        return {"status": "success", "task": {"counts": {"error": 1, "success": 2}}}

    monkeypatch.setattr(runner, "run_agent", attempt)
    assert main(["run", "task"]) == 1
    assert main(["run", "task"]) == 0
    assert paths[0] != paths[1] and not any(p.exists() for p in paths)
    assert initial == inspect_workspace(case)
    old, new = history("show", "task")["runs"]
    assert old["status"] == "fail" and new["status"] == "pass"
    assert "1 error" in history_text("compare", "task")
    stored = case_path("task") / "runs" / new["run_id"] / "work"
    assert (stored / "answer.py").read_bytes() == b"result = 42"
    assert not (stored / "scratch").exists()


def test_unsafe_artifact_retains_attempt_but_no_partial_files(case, monkeypatch):
    from src.evaluation import snapshot as files

    def oversized(work, prompt, settings):
        (work / "extra.txt").write_bytes(b"test")
        monkeypatch.setattr(files, "MAX_FILES", 2)
        return {"status": "success"}

    monkeypatch.setattr(runner, "run_agent", oversized)
    record = runner.evaluate("task", agent=True)
    assert record["status"] == "error" and record["verification"] is None
    assert not (case_path("task") / "runs" / record["run_id"] / "work").exists()
    assert "artifact_capture_failed" in history_text("show", "task")


@pytest.mark.parametrize("status", ["timeout", "cancelled", "error", "error_max_turns"])
def test_incomplete_runs_are_retained_without_fake_scores(case, monkeypatch, status):
    monkeypatch.setattr(runner, "run_agent", lambda *a: {"status": status})
    monkeypatch.setattr(runner, "verify", lambda *a, **kw: pytest.fail("no verdict"))
    assert main(["run", "task"]) == 2
    assert main(["run", "task"]) == 2
    report = history("compare", "task")
    assert not report["comparable"]
    assert all(row["status"] == status and row["verification"] is None for row in report["runs"])


@pytest.mark.asyncio
async def test_history_control_is_local_and_read_only(case):
    from src.server.agent_server import AgentServerConfig, _AgentSession

    session = _AgentSession("test", str(case), AgentServerConfig(), asyncio.get_running_loop(), asyncio.Queue())
    session._emit = Mock()

    async def call(view):
        await session._handle_control_request({"request_id": "id", "request": {
            "subtype": "eval_history", "view": view, "case_id": "task",
        }})
        return session._emit.call_args.args[0]["response"]["response"]

    assert "error" in await call("show")
    session.config = AgentServerConfig(single_session=True)
    assert "No runs yet" in (await call("show"))["output"]
    assert "error" in await call("run")
    assert not (case_path("task") / "runs").exists()


@pytest.mark.parametrize("approve", [False, True])
def test_real_worker_with_offline_provider(case, monkeypatch, approve):
    """Simulate model I/O and an approval, exercising real tools, permissions and scoring."""
    provider = """
from pathlib import Path
from src import config, providers
from src.providers.base import ChatResponse

import io, sys
class Terminal(io.StringIO):
    def isatty(self):
        return True

class Offline:
    def __init__(self, api_key=None, base_url=None, model=None):
        self.model = model
        self.calls = 0

    def chat_stream_response(self, *args, **kwargs):
        raise NotImplementedError

    def chat(self, messages, tools=None, **kwargs):
        assert ('reproduce interruption and replay' in str((messages, kwargs))) == isinstance(sys.stdin, Terminal)
        self.calls += 1
        path = str(Path.cwd() / 'answer.py')
        read = {'id': 'read1', 'name': 'Read', 'input': {'file_path': path}}
        edit = {'id': 'edit1', 'name': 'Edit',
                'input': {'file_path': path, 'old_string': 'result = 0', 'new_string': 'result = 42'}}
        tool = {1: read, 2: edit}.get(self.calls)
        return ChatResponse(
            model=self.model, content='finished', usage={'input_tokens': 9, 'output_tokens': 2},
            finish_reason='tool_use' if tool else 'stop',
            tool_uses=[tool] if tool else None,
        )

config.get_provider_config = lambda n: {'api_key': 'fake', 'default_model': 'fake'}
providers.get_provider_class = lambda n: Offline
providers.resolve_api_key = lambda n, c: 'fake'
"""
    # A piped "yes" must not approve an edit. Only an interactive user can.
    stream = "Terminal" if approve else "io.StringIO"
    provider += f"sys.stdin = {stream}('yes\\n')\n"
    monkeypatch.setattr(agent, "_WORKER_ENTRY", provider + agent._WORKER_ENTRY)
    run = runner.evaluate("task", agent=True, policy="retry" if approve else "base")
    assert run["agent"]["status"] == "success", run["agent"]
    assert run["agent"]["injected_sha256"] == run["policy"]["sha256"]
    assert run["agent"]["denials"] == int(not approve)
    traces = run["agent"]["traces"]
    assert [event["tool_name"] for event in traces] == ["Read", "Edit"]
    assert traces[0]["status"] == "success"
    assert traces[1]["file_written"] is approve
    assert run["agent"]["usage"]["input_tokens"] == 27
    assert run["status"] == ("pass" if approve else "fail")
    assert (case / "answer.py").read_bytes() == b"result = 0"
    assert "private task text" not in json.dumps(run)
