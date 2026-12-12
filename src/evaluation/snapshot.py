"""Byte-for-byte copies of small, explicitly chosen local evaluation fixtures."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path

from src.utils.shell_platform import find_git

MAX_FILES = 10_000
MAX_ENTRIES = 50_000
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024

# Apply to every copy, including a candidate's output. This is a filename
# filter, not secret detection. Only use trusted, reviewed test fixtures.
_SKIP_NAMES = {
    ".git", ".svn", ".hg", ".clawcodex", ".claude", ".codex", ".cursor",
    ".venv", "venv", ".tox", ".nox", "node_modules", "site-packages",
    ".cache", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "build", "dist", "target", ".next", "coverage", ".coverage",
    ".ssh", ".aws", ".kube", ".gnupg", ".docker", ".config", ".netrc",
    ".npmrc", ".pypirc", ".git-credentials", ".envrc", ".secrets",
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "credentials", "secrets",
    "credentials.json", "secrets.json", "secrets.toml", "secrets.yaml", "secrets.yml",
}


def _excluded(name: str) -> bool:
    key = name.casefold()
    return (
        key in _SKIP_NAMES or key == ".env" or key.startswith(".env.")
        or key.endswith((".pyc", ".pyo", ".pem", ".key", ".pfx", ".p12", ".env"))
    )


def _check_link(info: os.stat_result, name: str) -> None:
    # is_symlink alone misses directory junctions on Windows, including 3.10.
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Snapshot refuses links and reparse points: {name}")


def _git_ignored(root: Path, names: list[str]) -> set[str]:
    # A materialized snapshot has no .git. Do not let a *parent* repo's
    # ignore rules change its contents on restore. Git honors tracked files
    # even when they match new ignore rules. NUL framing preserves line breaks.
    git = root / ".git"
    if not names or not (git.is_file() or (git / "HEAD").is_file()):
        return set()
    try:
        result = subprocess.run(
            [find_git(), "-c", "core.fsmonitor=false", "check-ignore", "--stdin", "-z"],
            cwd=root, input=b"".join(os.fsencode(n) + b"\0" for n in names),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Timed out checking Git ignore rules") from exc
    if result.returncode not in (0, 1):
        raise ValueError("Cannot check Git ignore rules for this workspace")
    return {os.fsdecode(n) for n in result.stdout.split(b"\0") if n}


def _files(root: Path) -> list[str]:
    names: list[str] = []
    pending = [root]
    scanned = 0
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                scanned += 1
                if scanned > MAX_ENTRIES:
                    raise ValueError(f"Snapshot exceeds {MAX_ENTRIES} entries")
                path = Path(entry.path)
                info = entry.stat(follow_symlinks=False)
                _check_link(info, entry.name)
                if _excluded(entry.name):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode):
                    names.append(path.relative_to(root).as_posix())
                else:
                    raise ValueError(f"Snapshot refuses special files: {entry.name}")
    files = sorted(set(names) - _git_ignored(root, names))
    if len(files) > MAX_FILES:
        raise ValueError(f"Snapshot exceeds {MAX_FILES} files")
    return files


def _capture(source: Path, destination: Path | None) -> dict[str, str]:
    source = source.expanduser()
    _check_link(source.lstat(), source.name)
    root = source.resolve(strict=True)
    if destination is not None:
        destination = destination.expanduser()
        if destination.resolve().is_relative_to(root):
            raise ValueError("Snapshot destination must be outside the source")
        if os.path.lexists(destination):
            raise FileExistsError("Snapshot destination already exists")
    names = _files(root)
    if destination is not None:
        destination.mkdir(mode=0o700, parents=True)

    manifest: dict[str, str] = {}
    total = 0
    for name in names:
        path = root / name
        info = path.lstat()
        _check_link(info, name)
        total += info.st_size
        if info.st_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError(f"Snapshot size limit exceeded at {name}")
        with path.open("rb") as stream:
            data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError(f"File changed while taking snapshot: {name}")
        manifest[name] = hashlib.sha256(data).hexdigest()
        if destination is not None:
            out = destination / name
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("xb") as stream:
                stream.write(data)
            if os.name != "nt":
                out.chmod(0o600 | (info.st_mode & 0o111))
    return manifest


def inspect_workspace(source: Path) -> dict[str, str]:
    """Hash the same files as copy_workspace, without creating a destination."""
    return _capture(source, None)


def copy_workspace(source: Path, destination: Path) -> dict[str, str]:
    """Copy to a fresh directory and return relative POSIX paths and SHA-256.

    The caller owns the temporary parent and publishes the copy on success.
    """
    return _capture(source, destination)
