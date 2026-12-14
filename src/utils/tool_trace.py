"""Per-call timings and safe target labels. Never persist raw tool inputs or outputs."""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger(__name__)

# asyncio tasks and asyncio.to_thread both propagate context. A shared
# ToolContext, on the other hand, can be in use by several parallel reads.
_current: ContextVar[ToolTrace | None] = ContextVar("tool_trace", default=None)

# Select a label from known command words. Never echo arbitrary arguments,
# inline scripts, environment assignments or an executable's full path.
_PYTHON_MODULE = re.compile(
    r"python(?:3(?:\.\d+)?)?(?:\.exe)?(?:[ \t]+-[BIqu])*[ \t]+-m[ \t]+"
    r"(pytest|unittest|ruff|mypy|pip)(?=[ \t]|$)"
)
_COMMANDS = re.compile(
    r"(git(?:[ \t]+(?:status|diff|log|show|branch|rev-parse|ls-files|add|commit))?"
    r"|(?:npm|pnpm|yarn)(?:[ \t]+(?:test|run|build|install))?"
    r"|(?:go|cargo)(?:[ \t]+(?:test|build|run|check))?"
    r"|python3?|pytest|node|ruff|mypy|rg|grep|ls|cat|find|pwd)(?=[ \t]|$)"
)
_PROJECT_FILE = re.compile(
    r"(?:[\w-][\w. -]*\.(?:pyi?|js|jsx|ts|tsx|mjs|cjs|java|go|rs|c|cpp|h|hpp|cs|rb|php|"
    r"sh|ps1|sql|html|css|scss|vue|md|rst|txt|toml|json|ya?ml|xml|ipynb)"
    r"|Dockerfile|Makefile|README|LICENSE)", re.IGNORECASE
)
_SENSITIVE_FILE = re.compile(
    r"secret|credential|passwd|password|token|private|api[-_ ]?key|cookie|session|"
    r"(?:^|[._ -])(?:env|key|auth|oauth|ssh|aws|kube)(?:$|[._ -])|"
    r"id_(?:rsa|dsa|ecdsa|ed25519)|[a-z0-9]{24,}", re.IGNORECASE
)
_SENSITIVE_DIR = re.compile(
    r"(?:^|/)(?:\.(?:ssh|aws|kube|clawcodex|config|docker|gnupg)|secrets?|credentials?|keys?)/",
    re.IGNORECASE,
)


def trace_target(tool_name: str, tool_input: object) -> str | None:
    """Return an optional short target. Unknown and unsafe inputs stay unlabeled."""
    if not isinstance(tool_input, dict):
        return None
    if tool_name == "Bash":
        cmd = tool_input.get("command")
        if not isinstance(cmd, str):
            return None
        cmd = cmd[:256].lstrip(" \t")
        module = _PYTHON_MODULE.match(cmd)
        if module:
            return f"python -m {module[1]}"
        verb = _COMMANDS.match(cmd)
        return " ".join(verb[1].split()) if verb else None

    if tool_name not in ("Read", "Write", "Edit", "NotebookEdit"):
        return None
    path = tool_input.get("notebook_path" if tool_name == "NotebookEdit" else "file_path")
    if not isinstance(path, str) or len(path) > 4096 or not path.isprintable():
        return None
    path = path.replace("\\", "/")
    if "://" in path or "?" in path or "#" in path or _SENSITIVE_DIR.search(path):
        return None
    name = path.rsplit("/", 1)[-1]
    if len(name) > 72 or not _PROJECT_FILE.fullmatch(name) or _SENSITIVE_FILE.search(name):
        return None
    return name


_TEST_SCRIPT = re.compile(r"(?:smoke|tests?|test_[\w.-]+|[\w.-]+_tests?)\.py")
_NO_TEST_RUN = {
    "-h", "--help", "-V", "--version", "--co", "--collect-only", "--collectonly",
    "--fixtures", "--fixtures-per-test", "--markers", "--setup-plan", "--setup-only",
}


def public_check_result(tool_input: object, output: object) -> tuple[str, int | None]:
    """Recognize a single foreground check, not whether any assertions passed.

    Command arguments, test paths and stdout/stderr are never retained. Shell
    status is meaningful only if it belongs to the check itself. In particular
    a failed 'cd ... && pytest' may have stopped at cd.
    """
    unknown = ("unknown", None)
    if not isinstance(tool_input, dict) or not isinstance(output, dict):
        return unknown
    if tool_input.get("run_in_background") or any(
        output.get(key) for key in ("backgroundTaskId", "timed_out", "idle_timed_out", "interrupted")
    ):
        return unknown
    code = output.get("exit_code")
    if type(code) is not int or not 0 <= code <= 255 or code in (126, 127):
        return unknown
    command = tool_input.get("command")
    if not isinstance(command, str) or len(command) > 4096 or re.search(r"[\x00\r\n;|<>$#\x60()]", command):
        return unknown
    prefix, op, check = command.partition("&&")
    try:
        if op:
            location = shlex.split(prefix)
            if code != 0 or "&" in prefix or len(location) != 2 or location[0] != "cd":
                return unknown
        else:
            check = prefix
        if "&" in check:
            return unknown
        parts = shlex.split(check)
    except ValueError:
        return unknown
    if not parts or _NO_TEST_RUN.intersection(parts):
        return unknown
    if parts[0] in ("pytest", "pytest.exe"):
        return "pytest", code
    if not re.fullmatch(r"python(?:3(?:\.\d+)?)?(?:\.exe)?", parts[0]):
        return unknown
    args = iter(parts[1:])
    word = next(args, "")
    while re.fullmatch(r"-[BIqu]+", word):
        word = next(args, "")
    if word == "-m":
        module = next(args, "")
        if module in ("pytest", "unittest"):
            return module, code
    elif not word.startswith("-") and _TEST_SCRIPT.fullmatch(word.replace("\\", "/").rsplit("/", 1)[-1]):
        return "script", code
    return unknown


class ToolTrace:
    def __init__(
        self, tool_use_id: str, name: str, emit: Callable[[dict[str, Any]], None] | None
    ) -> None:
        self.tool_use_id = tool_use_id
        self.name = name
        self.target: str | None = None
        self.check_kind = "unknown"
        self.check_exit_code: int | None = None
        self.emit = emit
        self.status = "error"  # early returns, e.g. invalid input
        self.failed_phase: str | None = None
        self.file_written = False
        self.execution_ms: int | None = None
        self.phase = ""
        self.phase_ms: dict[str, int] = {}
        self.started = time.perf_counter()
        self.last_ms = 0

    def enter(self, phase: str) -> None:
        # An offloaded synchronous call can outlive cancellation of its task.
        if self.phase == "finished":
            return
        elapsed = round((time.perf_counter() - self.started) * 1000)
        if self.phase:
            self.phase_ms[self.phase] = self.phase_ms.get(self.phase, 0) + elapsed - self.last_ms
        if phase == "finished" and self.status == "error" and self.failed_phase is None:
            self.failed_phase = self.phase
        self.last_ms = elapsed
        self.phase = phase
        if self.emit is None:
            return
        event: dict[str, Any] = {
            "tool_use_id": self.tool_use_id,
            "tool_name": self.name,
            "phase": phase,
            "elapsed_ms": elapsed,
            "approval_ms": self.phase_ms.get("approval", 0),
            "file_written": self.file_written,
        }
        if phase == "finished":
            if self.target is not None:
                event["target"] = self.target
            if self.name == "Bash":
                event.update(check_kind=self.check_kind, check_exit_code=self.check_exit_code)
            event.update(
                status=self.status,
                failed_phase=self.failed_phase,
                phase_ms=dict(self.phase_ms),
                execution_ms=self.execution_ms,
                finished_at=time.time(),
            )
        try:
            self.emit(event)
        except Exception:
            logger.debug("Tool progress sink failed", exc_info=True)

    @contextmanager
    def track(self) -> Iterator[None]:
        token = _current.set(self)
        try:
            self.enter("validation")
            yield
        except asyncio.CancelledError:
            self.status = "cancelled"
            raise
        finally:
            _current.reset(token)
            self.enter("finished")

    @contextmanager
    def executing(self) -> Iterator[None]:
        from src.bootstrap.state import add_to_tool_duration

        self.enter("execution")
        start_ms = self.last_ms
        try:
            yield
        except BaseException:
            self.failed_phase = self.phase
            raise
        finally:
            # Use the same two boundaries as the phase breakdown. Rounding
            # a second clock interval independently can make a 1ms call
            # appear shorter than its own execution phase.
            self.enter("result")
            self.execution_ms = self.last_ms - start_ms
            add_to_tool_duration(self.execution_ms)


@contextmanager
def tool_phase(phase: str) -> Iterator[None]:
    """Temporarily distinguish nested blocking work from the enclosing stage."""
    trace = _current.get()
    if trace is None or trace.phase == "finished":
        yield
        return
    previous = trace.phase
    trace.enter(phase)
    try:
        yield
    finally:
        trace.enter(previous)


def mark_file_written() -> None:
    """Signal a successful write before bookkeeping or diff generation."""
    trace = _current.get()
    if trace is not None and trace.name in ("Write", "Edit") and trace.phase != "finished":
        trace.file_written = True
        trace.enter("after_write")
