import hashlib
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

from src.evaluation import swe_artifact as swe
from src.evaluation.snapshot import copy_workspace

SRC = "src/_pytest/main.py"


def _archive(tmp_path, files, links=(), compressed=True):
    path = tmp_path / "source.tar"
    with tarfile.open(path, "w:gz" if compressed else "w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, kind in links:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.linkname = "../../other.py"
            tar.addfile(info)
    return path


@pytest.mark.parametrize("prefix", ["pytest-0123abc/", "testbed/", "./", ""])
def test_extract_public_sources(tmp_path, prefix):
    source = b"print('a')\r\n"
    files = {SRC: source, "testing/test_main.py": b"pass\n"}
    for name in [
        ".git/config", "src/.claude/chat.md", "src/credentials.json", "src/__pycache__/x.py",
        ".tox/src/y.py", "src/.env.py", "src/AGENTS.md", "src/site-packages/config.py",
        "src/venv/loader.py", "test_patch.diff", "src/_pytest/main.pyc",
    ]:
        files[name] = b"ignored"
    path = _archive(
        tmp_path, {prefix + name: data for name, data in files.items()},
        [(prefix + "src/s.py", tarfile.SYMTYPE), (prefix + "src/h.py", tarfile.LNKTYPE)],
        compressed=prefix.startswith("pytest-"),
    )
    base = tmp_path / "base"
    manifest = swe.extract_workspace(path, base)
    assert manifest == copy_workspace(base, tmp_path / "work")
    assert list(manifest) == [SRC, "testing/test_main.py"]
    assert manifest[SRC] == hashlib.sha256(source).hexdigest()
    assert not (base / ".git").exists()
    with pytest.raises(FileExistsError):
        swe.extract_workspace(path, base)


@pytest.mark.parametrize("path", [
    "src/../escape.py", "/src/evil.py", "src/./file.py", "src/aux.py", "src/COM1.py",
    "src/dir./bad.py", "src/dir /bad.py", r"src\evil.py", "src/f:stream.py", "C:/src/foo.py",
])
def test_invalid_archive_paths_never_publish_partial_tree(tmp_path, path):
    archive = _archive(tmp_path, {SRC: b"x", path: b"escape"})
    with pytest.raises(ValueError, match="Unsafe"):
        swe.extract_workspace(archive, tmp_path / "base")
    assert list(tmp_path.iterdir()) == [archive]


def test_collisions_missing_source_and_size_bound(tmp_path, monkeypatch):
    for files, error in [
        ({SRC: b"a", "src/_pytest/MAIN.py": b"b"}, "Duplicate"),
        ({"testing/test_only.py": b"a"}, "Expected"),
    ]:
        with pytest.raises(ValueError, match=error):
            swe.extract_workspace(_archive(tmp_path, files), tmp_path / "base")
    monkeypatch.setattr(swe, "MAX_FILE_BYTES", 2)
    with pytest.raises(ValueError, match="limit"):
        swe.extract_workspace(_archive(tmp_path, {SRC: b"123"}), tmp_path / "base")


def _trees(tmp_path, files=None):
    base, work = tmp_path / "base", tmp_path / "work"
    swe.extract_workspace(_archive(tmp_path, files or {SRC: b"ok\n"}), base)
    copy_workspace(base, work)
    return base, work, tmp_path / "answer.patch"


@pytest.mark.skipif(not shutil.which("git"), reason="Git not installed")
def test_patch_roundtrip_without_repository(tmp_path):
    before = {SRC: b"foo\nbar", "src/a.py": b"a\r\nb\r\n", "src/b.py": b"", "src/c.py": b"c\n"}
    after = {SRC: "foo\n修复".encode(), "src/a.py": b"a\r\nc\r\n", "src/b.py": b"b\n", "src/c.py": b""}
    base, work, patch = _trees(tmp_path, before)
    for name, data in after.items():
        (work / name).write_bytes(data)
    assert swe.export_patch(base, work, patch) == sorted(before)
    assert b"\\ No newline at end of file\n" in patch.read_bytes()
    for flags in [["--check"], []]:
        subprocess.run(
            ["git", "-c", "core.autocrlf=false", "apply", *flags, str(patch)], cwd=base,
            check=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path)},
        )
    assert {name: (base / name).read_bytes() for name in after} == after


def test_unchanged_outputs_and_destination_checks(tmp_path):
    base, work, patch = _trees(tmp_path)
    assert swe.export_patch(base, work, patch) == []
    assert patch.read_bytes() == b""
    with pytest.raises(FileExistsError):
        swe.export_patch(base, work, patch)
    with pytest.raises(ValueError, match="outside"):
        swe.export_patch(base, work, work / "patch")
    with pytest.raises(ValueError, match="separate"):
        swe.export_patch(base, base, patch)


@pytest.mark.parametrize("path", [
    "testing/test_a.py", "src/test_a.py", "src/tests/a.py", "src/conftest.py", "src/setup.py",
    "src/readme.md", ".env", "src/new.py", "src/config.ini", "doc/example.py",
])
def test_unapproved_changes_produce_no_patch(tmp_path, path):
    files = {SRC: b"old"}
    if path != "src/new.py":
        files[path] = b"read-only"
    base, work, patch = _trees(tmp_path, files)
    (work / SRC).write_bytes(b"new")
    (work / path).write_bytes(b"changed")
    with pytest.raises(ValueError, match="forbidden|Only edits"):
        swe.export_patch(base, work, patch)
    assert not patch.exists()


def test_binary_and_missing_source(tmp_path):
    base, work, patch = _trees(tmp_path)
    (work / SRC).write_bytes(b"hello\0")
    with pytest.raises(ValueError, match="Binary"):
        swe.export_patch(base, work, patch)
    (work / SRC).unlink()
    with pytest.raises(ValueError, match="deletions"):
        swe.export_patch(base, work, patch)


@pytest.mark.parametrize("mode,attrs,links", [
    (stat.S_IFREG, 0, 2), (stat.S_IFLNK, 0, 1), (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT, 1),
])
def test_link_refused_without_windows_link_privileges(tmp_path, monkeypatch, mode, attrs, links):
    base, work, patch = _trees(tmp_path)
    original = Path.lstat
    info = SimpleNamespace(st_mode=mode, st_file_attributes=attrs, st_nlink=links)
    monkeypatch.setattr(Path, "lstat", lambda p: info if p == work / SRC else original(p))
    with pytest.raises(ValueError, match="links"):
        swe.export_patch(base, work, patch)


def test_only_public_issue_in_prompt():
    prompt = swe.build_prompt({
        "problem_statement": "Public issue goes here",
        "patch": "secret", "test_patch": "secret", "hints_text": "secret", "FAIL_TO_PASS": "secret",
    })
    assert "Public issue goes here" in prompt and "secret" not in prompt
    assert "Do not run shell commands" in prompt
    with pytest.raises(ValueError, match="problem_statement"):
        swe.build_prompt({"problem_statement": " "})
