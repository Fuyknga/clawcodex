"""Offline tests of the SWE-bench worker including a real AgentServer turn."""

import json
import os

import pytest

from src.evaluation import agent
from src.evaluation.swe_worker import _Source, run_swe_agent, STATIC_TOOLS
from src.evolution.policy import fingerprint


@pytest.fixture
def public(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWCODEX_CONFIG_DIR", str(tmp_path / "profile"))
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "src/answer.py").write_bytes(b"answer = 0\n")
    (work / "testing").mkdir()
    (work / "testing/test_answer.py").write_bytes(b"assert answer == 42\n")
    (tmp_path / "private.py").write_bytes(b"not public")
    return work


def test_static_tool_surface(public):
    registry = _Source(public).registry()
    assert tuple(t.name for t in registry.list_tools()) == STATIC_TOOLS
    assert registry.get("Bash") is None and registry.get("WebFetch") is None
    assert registry.get("Agent") is None and registry.get("ToolSearch") is None
    def call(name, **args):
        return registry.get(name).call(args, None)

    assert call("Write", file_path="src/answer.py", content="x").is_error
    assert call("Read", file_path="testing/test_answer.py").output.startswith("1\tassert")
    assert call("Write", file_path="testing/test_answer.py", content="x").is_error
    assert "src/answer.py" in call("Glob", pattern="**/*.py").output
    assert "src/answer.py:1" in call("Grep", pattern="answer", path="src").output
    assert call("Grep", pattern="not", path="..").is_error
    for path in ("../private.py", str(public.parent / "private.py"), "src/../private.py",
                 ".git/config", ".clawcodex/config.json", ".env", "NUL", "src/answer.py:stream",
                 r"\\server\share\path.py", r"\\?\C:\secrets", "src/new.py"):
        assert registry.get("Read").check_permissions({"file_path": path}, None).behavior == "deny"
        assert call("Read", file_path=path).is_error
        assert call("Write", file_path=path, content="x").is_error
    assert not call("Read", file_path=str(public / "src/answer.py")).is_error
    assert not call("Write", file_path="./src/answer.py", content="answer = 42").is_error
    assert (public / "src/answer.py").read_bytes() == b"answer = 42"
    assert (public.parent / "private.py").read_bytes() == b"not public"


def test_reject_hard_links(public):
    path = public / "src/answer.py"
    source = _Source(public)
    os.link(path, public.parent / "alias.py")
    assert source.call("Read", {"file_path": "src/answer.py"}, None).is_error
    with pytest.raises(ValueError):
        run_swe_agent(public, "", {})


def test_reject_local_config_before_launch(public):
    (public / ".env").write_bytes(b"hidden")
    with pytest.raises(ValueError, match="control files"):
        run_swe_agent(public, "", {})


def test_static_agent_real_turn_offline(public, monkeypatch):
    provider = """
from src import config, providers
from src.providers.base import ChatResponse
class Offline:
    def __init__(self, api_key=None, base_url=None, model=None):
        self.model = model
        self.calls = 0
    def chat_stream_response(self, *args, **kwargs):
        raise NotImplementedError
    def chat(self, messages, tools=None, **kwargs):
        assert 'Static repair only' in str(messages)
        assert 'reproduce interruption and replay' in str((messages, kwargs))
        assert 'Bash' not in str(tools)
        self.calls += 1
        path = 'src/answer.py'
        ops = {
            1: ('Read', {'file_path': '../private.py'}),
            2: ('Read', {'file_path': path}),
            3: ('Edit', {'file_path': path, 'old_string': 'answer = 0', 'new_string': 'answer = 42'}),
        }
        op = ops.get(self.calls)
        return ChatResponse(
            model=self.model, content='finished', usage={'input_tokens': 9, 'output_tokens': 2},
            finish_reason='tool_use' if op else 'stop',
            tool_uses=[{'name': op[0], 'input': op[1], 'id': str(self.calls)}] if op else None,
        )
config.get_provider_config = lambda n: {'api_key': 'fake', 'default_model': 'fake'}
providers.get_provider_class = lambda n: Offline
providers.resolve_api_key = lambda n, c: 'fake'
"""
    monkeypatch.setattr(agent, "_WORKER_ENTRY", provider + agent._WORKER_ENTRY)
    settings = dict(provider="offline", model="fake", max_turns=6, timeout=35, policy="retry")
    report = run_swe_agent(public, "example public issue", settings)
    assert report["status"] == "success", report
    assert report["injected_sha256"] == fingerprint("retry")
    assert report["usage"]["input_tokens"] == 36
    assert report["approvals"] == report["denials"] == 0
    assert [t["status"] for t in report["traces"]] == ["denied", "success", "success"]
    assert report["traces"][-1]["file_written"]
    assert (public / "src/answer.py").read_bytes() == b"answer = 42\n"
    assert "example public issue" not in json.dumps(report)
