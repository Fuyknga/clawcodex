"""Local, named task fixtures. Only explicitly selected projects are captured."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
from tempfile import TemporaryDirectory
from typing import Any

from src import __version__
from src.utils.clawcodex_dirs import get_user_config_dir

from .snapshot import copy_workspace

CASE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
_MAX_PROMPT = 256 * 1024
_MAX_VERIFIER = 2 * 1024 * 1024


def store() -> Path:
    path = os.environ.get("CLAWCODEX_EVAL_DIR")
    return (Path(path).expanduser() if path else get_user_config_dir() / "eval").resolve()


def case_path(name: str) -> Path:
    if not isinstance(name, str) or not CASE_ID.fullmatch(name) or re.fullmatch(
        r"con|prn|aux|nul|com\d|lpt\d", name
    ):
        raise ValueError("Use a case name with 1-48 lowercase letters, digits, _ or -.")
    root = store()
    path = root / name
    if path.resolve() != path:
        raise ValueError("A case directory must not be a link.")
    return path


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(path: Path, limit: int) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError(f"Expected a regular file of at most {limit} bytes: {path.name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"File exceeds size limit: {path.name}")
    return data


def write_json(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


def revision(folder: Path, *, runner: bool = False) -> dict:
    """Record local revisions without contacting remotes or storing diff text."""
    info = {}
    if runner:
        info = {"clawcodex": __version__, "python": platform.python_version(), "os": platform.system()}
    if not (folder / ".git").exists():
        return info

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "-c", "core.fsmonitor=false", *args], cwd=folder, check=True, timeout=5,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ).stdout

    try:
        info["commit"] = git("rev-parse", "--verify", "HEAD").decode("ascii").strip()
        if runner:
            # Also fingerprint uncommitted Python sources when comparing local iterations.
            changed = git("diff", "--no-ext-diff", "--name-only", "-z", "HEAD", "--", "src")
            changed += git("ls-files", "-oz", "--exclude-standard", "--", "src")
            entries = {}
            for key in sorted(set(changed.split(b"\0"))):
                if key.endswith(b".py"):
                    p = folder / os.fsdecode(key)
                    entries[os.fsdecode(key)] = digest(read_file(p, 16 << 20)) if p.exists() else None
            info["patch"] = digest(json.dumps(entries, sort_keys=True).encode()) if entries else None
    except (OSError, subprocess.SubprocessError, ValueError):
        info["revision_incomplete"] = True
    return info


def runner_version() -> dict:
    return revision(Path(__file__).resolve().parents[2], runner=True)


def _fingerprint(data: dict) -> str:
    keys = ("schema", "files", "prompt_sha256", "verifier_sha256", "settings")
    return digest(json.dumps({k: data[k] for k in keys}, sort_keys=True).encode())


def snapshot(
    name: str, source: Path, verifier: Path, *, prompt: str | None = None,
    ticket: str = "ticket.txt", provider: str, model: str, max_turns: int = 20,
    timeout: int = 300, verify_timeout: int = 60,
) -> dict[str, Any]:
    """Publish a complete case once. Never replace an existing baseline."""
    path = case_path(name)
    if path.exists():
        raise ValueError(f"Case {name} already exists. Choose another name.")
    if path.is_relative_to(source.resolve()) or source.resolve().is_relative_to(store()):
        raise ValueError("Select a source directory outside the evaluation store.")
    if verifier.suffix.lower() != ".py" or verifier.resolve().is_relative_to(source.resolve()):
        raise ValueError("Provide a trusted Python unittest verifier outside the task directory.")
    check = read_file(verifier, _MAX_VERIFIER)
    if not check.strip():
        raise ValueError("Empty verifier.")
    if not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,159}", v)
               for v in (provider, model)):
        raise ValueError("Specify --provider and --model using model identifiers.")
    if not (1 <= max_turns <= 200 and 1 <= timeout <= 3600 and 1 <= verify_timeout <= 600):
        raise ValueError("Expected 1-200 turns, 1-3600 agent seconds, 1-600 verification seconds.")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=path.parent, prefix=".snapshot-") as scratch:
        staging = Path(scratch) / name
        staging.mkdir(mode=0o700)
        files = copy_workspace(source, staging / "work")
        if not files:
            raise ValueError("No task files found.")
        if digest(check) in files.values():
            raise ValueError("The workspace contains a copy of the verifier.")
        if prompt is None:
            key = ticket.replace("\\", "/")
            if key not in files:
                raise ValueError("Ticket missing in snapshot. Supply --ticket <relative path> or --prompt.")
            prompt = read_file(staging / "work" / key, _MAX_PROMPT).decode("utf-8-sig")
        encoded = prompt.encode("utf-8")
        if not prompt.strip() or len(encoded) > _MAX_PROMPT:
            raise ValueError("Provide a nonempty UTF-8 prompt of at most 256 KiB.")
        data = {
            "schema": 1, "case_id": name, "created": now(), "files": files,
            "source": revision(source), "created_by": runner_version(),
            "prompt_sha256": digest(encoded), "verifier_sha256": digest(check),
            "settings": {
                "provider": provider, "model": model, "max_turns": max_turns, "timeout": timeout,
                "verify_timeout": verify_timeout, "permission_mode": "default",
            },
        }
        data["fingerprint"] = _fingerprint(data)
        (staging / "prompt.txt").write_bytes(encoded)
        (staging / "acceptance.py").write_bytes(check)
        write_json(staging / "snapshot.json", data)
        staging.rename(path)
    return data


def metadata(name: str) -> dict:
    data = json.loads(read_file(case_path(name) / "snapshot.json", 16 << 20))
    try:
        if (data["schema"] != 1 or data["case_id"] != name
                or data["fingerprint"] != _fingerprint(data)):
            raise ValueError("Snapshot manifest has changed.")
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid snapshot manifest.") from exc
    return data


def inputs(name: str) -> tuple[dict, str, bytes]:
    path = case_path(name)
    data = metadata(name)
    prompt = read_file(path / "prompt.txt", _MAX_PROMPT)
    verifier = read_file(path / "acceptance.py", _MAX_VERIFIER)
    if digest(prompt) != data["prompt_sha256"] or digest(verifier) != data["verifier_sha256"]:
        raise ValueError("Task prompt or acceptance script changed after capture.")
    return data, prompt.decode("utf-8"), verifier


def restore(name: str, dest: Path) -> dict:
    """Materialize verified files in a new directory, never in the original tree."""
    data, _, _ = inputs(name)
    dest = dest.absolute()
    if dest.exists() or dest.is_symlink() or dest.resolve().is_relative_to(store()):
        raise ValueError("Restore into a new directory outside the evaluation store.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".restore-") as scratch:
        copy = Path(scratch) / "work"
        if copy_workspace(case_path(name) / "work", copy) != data["files"]:
            raise ValueError("Workspace changed after capture.")
        copy.rename(dest)
    return data
