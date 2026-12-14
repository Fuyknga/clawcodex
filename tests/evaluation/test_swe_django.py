"""Offline workspace and patch checks for the Django SWE-bench trials."""

import io
import tarfile

import pytest

from src.evaluation.swe_artifact import build_prompt, extract_workspace, export_patch
from src.evaluation.swe_worker import _Source

REPO = "django/django"
SOURCE = "django/db/models/query.py"
FRAMEWORK = "django/test/testcases.py"
READ_ONLY = (
    "tests/forms/test_fields.py", "docs/howto.py", "django/project/tests.py",
    "django/conf/global_settings.py", "django/conf/project_template/settings.py",
    "django/test/test_suite.py", "django/test/tests/helpers.py", "django/conftest.py",
)


def _archive(tmp_path, prefix):
    archive = tmp_path / "django.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name in (SOURCE, FRAMEWORK, *READ_ONLY, "src/unrelated.py", ".env", "django/.hidden.py"):
            member = tarfile.TarInfo(prefix + name)
            data = b"answer = 0\n"
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return archive


@pytest.mark.parametrize("prefix", ["django-123abc/", "testbed/", "./", ""])
def test_repo_specific_archive_and_prompt(tmp_path, prefix):
    work = tmp_path / "work"
    files = extract_workspace(_archive(tmp_path, prefix), work, repo=REPO)
    assert set(files) == {SOURCE, FRAMEWORK, *READ_ONLY}
    prompt = build_prompt({"repo": REPO, "problem_statement": "issue", "patch": "private"})
    assert "Django checkout" in prompt and "under django/" in prompt
    assert "private" not in prompt and "pytest" not in prompt
    source = _Source(work)
    assert "django/" in source.instructions() and "src/" not in source.instructions()


def test_mixed_layout_refused_and_pytest_remains_default(tmp_path):
    base, work = tmp_path / "base", tmp_path / "work"
    archive = _archive(tmp_path, "")
    issue = dict(problem_statement="public")
    assert build_prompt(issue) == build_prompt(dict(issue, repo="pytest-dev/pytest"))
    assert "under src/" in build_prompt(issue)
    with pytest.raises(ValueError, match="Unsupported"):
        build_prompt(dict(issue, repo="unknown/repo"))
    for target in (base, work):
        files = extract_workspace(archive, target)
        assert "src/unrelated.py" in files and SOURCE not in files
        (target / "django").mkdir()
        (target / "django/extra.py").write_text("x")
    with pytest.raises(ValueError, match="single source root"):
        _Source(work)
    with pytest.raises(ValueError, match="single source root"):
        export_patch(base, work, tmp_path / "patch")


def test_django_source_permissions_and_export(tmp_path):
    archive = _archive(tmp_path, "django-123abc/")
    base, work = tmp_path / "base", tmp_path / "work"
    for target in (base, work):
        extract_workspace(archive, target, repo=REPO)
    source = _Source(work)
    for name in (SOURCE, FRAMEWORK, *READ_ONLY):
        change = dict(file_path=name, content="answer = 42\n")
        assert source.call("Write", change, None).is_error
        assert not source.call("Read", dict(file_path=name), None).is_error
        assert source.call("Write", change, None).is_error == (name in READ_ONLY)
    assert source.call("Write", dict(file_path="django/new.py", content="x"), None).is_error
    assert export_patch(base, work, tmp_path / "answer.diff") == [SOURCE, FRAMEWORK]
    for name in READ_ONLY:
        (work / name).write_bytes(b"changed")
        with pytest.raises(ValueError, match="Only edits"):
            export_patch(base, work, tmp_path / "invalid.diff")
        (work / name).write_bytes((base / name).read_bytes())
