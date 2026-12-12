import hashlib
import os
import shutil
import stat
import subprocess
from types import SimpleNamespace

import pytest

from src.evaluation import snapshot
from src.evaluation.snapshot import copy_workspace, inspect_workspace


def test_copy_roundtrip_is_sorted_and_independent(tmp_path):
    source, dest = tmp_path / "input", tmp_path / "copy"
    (source / "资料").mkdir(parents=True)
    raw = b"\x00\xff\r\n"
    (source / "资料" / "x y").write_bytes(raw)
    script = source / "run"
    script.write_bytes(b"hello")
    script.chmod(0o755)
    for name in [
        ".env", ".env.local", ".ssh/id_rsa", "nested/credentials.json", "p.key",
        ".clawcodex/config.json", ".git/config", "__pycache__/foo", "dist/run",
        "vendor/node_modules/dep", ".venv/script", "src/.ENV.PRODUCTION",
    ]:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"excluded")

    before = inspect_workspace(source)
    assert list(before) == ["run", "资料/x y"]
    assert before["资料/x y"] == hashlib.sha256(raw).hexdigest()
    assert copy_workspace(source, dest) == before == inspect_workspace(dest)
    assert (dest / "资料" / "x y").read_bytes() == raw
    assert not (dest / ".env").exists() and not (dest / ".git").exists()
    if os.name != "nt":
        assert (dest / "run").stat().st_mode & stat.S_IXUSR
    (dest / "run").write_bytes(b"changed")
    assert inspect_workspace(source) == before != inspect_workspace(dest)


@pytest.mark.skipif(not shutil.which("git"), reason="Git not installed")
def test_git_working_files_including_dirty_and_untracked(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "tracked.data").write_bytes(b"old")
    subprocess.run(["git", "add", "--force", "tracked.data"], cwd=repo, check=True)
    (repo / ".gitignore").write_text("*.data\n", encoding="utf-8")
    (repo / "tracked.data").write_bytes(b"changed")
    (repo / "ignored.data").write_bytes(b"exclude")
    (repo / "未跟踪.py").write_bytes(b"untracked")
    dest = tmp_path / "restored"
    manifest = copy_workspace(repo, dest)
    assert list(manifest) == [".gitignore", "tracked.data", "未跟踪.py"]
    assert (dest / "tracked.data").read_bytes() == b"changed"
    assert not (dest / "ignored.data").exists()
    assert manifest == inspect_workspace(dest)


def test_refuses_reuse_and_nested_destinations(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(FileExistsError):
        copy_workspace(source, other)
    with pytest.raises(ValueError, match="outside"):
        copy_workspace(source, source / "recursive")
    assert not list(source.iterdir())


@pytest.mark.parametrize("limit", ["MAX_ENTRIES", "MAX_FILES", "MAX_FILE_BYTES", "MAX_TOTAL_BYTES"])
def test_limits_fail_instead_of_truncating(tmp_path, monkeypatch, limit):
    (tmp_path / "test").write_bytes(b"123")
    monkeypatch.setattr(snapshot, limit, 0)
    with pytest.raises(ValueError, match="exceed"):
        inspect_workspace(tmp_path)


def test_windows_junction_is_rejected_without_requiring_creation_privileges():
    junction = SimpleNamespace(
        st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
    )
    with pytest.raises(ValueError, match="reparse"):
        snapshot._check_link(junction, "junction")


def test_symlinks_never_followed(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    link = root / "escape"
    try:
        link.symlink_to(tmp_path, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    for source in [root, link]:
        with pytest.raises(ValueError, match="links"):
            inspect_workspace(source)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only")
def test_fifo_is_rejected_before_open(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(ValueError, match="special"):
        inspect_workspace(tmp_path)
