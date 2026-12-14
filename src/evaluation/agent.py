"""One explicit, permission-aware ClawCodex attempt in a fresh process."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from .cases import read_file, write_json

TOOLS = ("Read", "Glob", "Grep", "Edit", "Write", "Bash")
_WORKER_ENTRY = "from src.evaluation.agent import _worker; _worker()"


def _ask(request: dict) -> bool:
    # Never auto-approve a pending question, including when piped into a job.
    if (not sys.stdin.isatty() or request.get("subtype") != "can_use_tool"
            or request.get("tool_name") not in TOOLS):
        return False

    def show(text: str) -> str:
        # Keep code legible but never interpret terminal control sequences.
        return "".join(c if c.isprintable() or c == "\n" else ascii(c)[1:-1] for c in text)

    print(f"\n[{request['tool_name']}] Review this call", file=sys.stderr)
    for key, value in (request.get("input") or {}).items():
        value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        print(f"  {show(key)}: {show(value).replace(chr(10), chr(10) + '    ')}", file=sys.stderr)
    if request.get("warning"):
        print(show(str(request["warning"])), file=sys.stderr)
    print("Allow this tool call once? [y/N] ", file=sys.stderr, end="", flush=True)
    return sys.stdin.readline().strip().lower() in {"y", "yes"}


async def _turn(workspace: Path, prompt: str, settings: dict, *, static_swe: bool = False) -> dict:
    from src.server.agent_server import AgentServerConfig, make_spawn_agent

    tools = TOOLS
    source = None
    if static_swe:
        from .swe_worker import STATIC_TOOLS, _install_static_tools

        tools = STATIC_TOOLS
        source = _install_static_tools(workspace)
        prompt = source.instructions() + prompt
    config = AgentServerConfig(
        provider_name=settings["provider"], model=settings["model"],
        max_turns=settings["max_turns"], permission_mode="default",
        allowed_tools=tools, evaluation=True, evaluation_policy=settings.get("policy", "base"),
    )
    session_id = "eval-" + uuid4().hex
    agent = await make_spawn_agent(config)(session_id, str(workspace), "default")
    report = {"session_id": session_id, "status": "error", "approvals": 0, "denials": 0}
    try:
        if source is not None and not source.ready:
            return {**report, "reason": "static_registry_unavailable"}
        await agent.send_to_agent({"type": "user", "message": {"role": "user", "content": prompt}})
        async for event in agent.messages_from_agent():
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                report.update({k: event.get(k) for k in ("model", "provider", "permission_mode", "injected_sha256")})
            elif kind == "control_request":
                allowed = not static_swe and _ask(event.get("request", {}))
                report["approvals" if allowed else "denials"] += 1
                await agent.send_to_agent({"type": "control_response", "response": {
                    "request_id": event["request_id"], "subtype": "success",
                    "response": {"behavior": "allow" if allowed else "deny"},
                }})
            elif kind == "tool_progress" and event["phase"] == "finished":
                print(f"{event['tool_name']} {event['status']} {event['elapsed_ms']}ms",
                      file=sys.stderr, flush=True)
            elif kind == "result":
                usage = event.get("usage") or {}
                report.update(
                    status=event["subtype"], duration_ms=event.get("duration_ms"),
                    turns=event.get("num_turns"), cost_usd=event.get("total_cost_usd") if usage else None,
                    usage={k: usage[k] for k in ("input_tokens", "output_tokens",
                           "cache_read_input_tokens", "cache_creation_input_tokens") if k in usage},
                )
                # Use the same server summary as /trace, never persist the conversation.
                await agent.send_to_agent({"type": "control_request", "request_id": "trace",
                                           "request": {"subtype": "tool_traces", "view": "task"}})
            elif kind == "control_response" and event["response"].get("request_id") == "trace":
                history = event["response"].get("response", {})
                if history.get("tasks"):
                    report.update(task=history["tasks"][-1], traces=history["traces"])
                elif report["status"] == "error":
                    report["reason"] = "agent_initialization_error"
                break
    finally:
        await agent.shutdown()
    return report


def _worker() -> None:
    root = Path.cwd().parent
    request = json.loads((root / "request.json").read_text(encoding="utf-8"))
    report = asyncio.run(_turn(Path.cwd(), request["prompt"], request["settings"],
                               static_swe=sys.argv[2:] == ["--static-swe"]))
    write_json(root / "reply.json", report)


def run_agent(workspace: Path, prompt: str, settings: dict, *, _static_swe: bool = False) -> dict:
    """The parent keeps the verifier outside the worker directory until exit."""
    root = workspace.parent
    write_json(root / "request.json", {"prompt": prompt, "settings": settings})
    # Pin imports to the installed checkout rather than possible src/ files
    # in the fixture. A fresh interpreter also isolates agent-loop globals.
    code = "import sys; sys.path.insert(0, sys.argv[1])\n" + _WORKER_ENTRY
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", "-c", code, str(Path(__file__).resolve().parents[2])]
    if _static_swe:
        cmd.append("--static-swe")
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "CLAWCODEX_EVAL_DIR"):
        env.pop(name, None)
    env["CLAWCODEX_WORKSPACE"] = str(workspace)
    print(f"Running {settings['provider']}/{settings['model']} in {workspace}", file=sys.stderr)
    try:
        subprocess.run(cmd, cwd=workspace, timeout=settings["timeout"], check=True,
                       stdout=subprocess.DEVNULL, env=env)
        return json.loads(read_file(root / "reply.json", 2 << 20))
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
    except KeyboardInterrupt:
        return {"status": "cancelled"}
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {"status": "error", "reason": "agent_process_error"}
