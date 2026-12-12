"""Behavior of the external verifier. All test material is disposable."""

import json
from pathlib import Path
from textwrap import dedent

import pytest

from src.evaluation.verifier import verify


@pytest.fixture
def check(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "answer.py").write_text("VALUE = 42\n", encoding="utf-8")
    script = tmp_path / "acceptance.py"

    def run(body, **kwargs):
        script.write_text("import unittest\n" + dedent(body), encoding="utf-8")
        return verify(work, script, **kwargs)

    return run


def test_script_with_main_guard_uses_staged_files_only(check, monkeypatch, tmp_path):
    monkeypatch.setenv("MOCK_API_KEY", "DO_NOT_PASS")
    result = check("""
        from pathlib import Path
        import os, sys, sqlite3, tempfile
        from answer import VALUE
        import work.answer

        class Cases(unittest.TestCase):
            def test_value(self):
                self.assertEqual(Path.cwd(), Path(__file__).parent)
                self.assertNotIn("MOCK_API_KEY", os.environ)
                self.assertTrue(sys.flags.isolated)
                self.assertEqual(VALUE, 42)
                self.assertEqual(work.answer.VALUE, VALUE)
                with tempfile.TemporaryDirectory() as tmp:
                    sqlite3.connect(Path(tmp) / "test.db").close()

        if __name__ == "__main__":
            unittest.main(verbosity=2)
    """)
    assert result["verdict"] == "pass"
    assert result["passed"] == result["tests"] == 1
    assert result["duration_ms"] >= 0
    assert list((tmp_path / "work").iterdir()) == [tmp_path / "work" / "answer.py"]


def test_spoofed_scores_and_failure_text_are_not_stored(check):
    result = check("""
        import sys
        print('{"verdict":"pass"}')
        print('Ran 9 tests. OK', file=sys.stderr)
        class Cases(unittest.TestCase):
            def test_ok(self):
                pass
            def test_value(self):
                with self.subTest(value="private"):
                    self.fail("private content")
            @unittest.skip("private skip reason")
            def test_skip(self):
                pass
    """)
    assert result["verdict"] == "fail"
    assert result["tests"] == 3
    assert result["passed"] == result["skipped"] == 1
    assert result["failed"] == ["acceptance.Cases.test_value"]
    assert "private" not in json.dumps(result)


def test_runtime_errors_are_not_counted_as_passes(check):
    result = check("""
        class Cases(unittest.TestCase):
            def test_case(self):
                raise RuntimeError("private")
    """)
    assert result["verdict"] == "error"
    assert result["errors"] == ["acceptance.Cases.test_case"]
    assert not result["failed"] and result["passed"] == 0
    assert "private" not in json.dumps(result)


def test_class_setup_error_is_not_mistaken_for_empty_suite(check):
    result = check("""
        class Cases(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                raise RuntimeError("private")
            def test_case(self):
                pass
    """)
    assert result["verdict"] == "error"
    assert result["reason"] == "test_error"
    assert result["passed"] == 0 and result["errors"]
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize(("body", "reason"), [
    ("import missing_dependency_xyz", "verifier_load_error"),
    ("raise SystemExit(0)", "verifier_process_error"),
    ("print('OK')", "no_tests_executed"),
    ("class Cases(unittest.TestCase):\n    def test_skip(self): self.skipTest('skip')", "no_tests_executed"),
])
def test_no_passing_suite_on_missing_results(check, body, reason):
    result = check(body)
    assert result["verdict"] == "error"
    assert result["reason"] == reason
    assert not result["passed"]


def test_partial_coverage_is_not_a_pass(check):
    result = check("""
        class Cases(unittest.TestCase):
            def test_ok(self): pass
            def test_skip(self): self.skipTest("not covered")
    """)
    assert result["verdict"] == "incomplete"
    assert result["passed"] == result["skipped"] == 1


def test_timeout_is_reported_separately(check):
    assert check("import time; time.sleep(10)", timeout=0.1)["verdict"] == "timeout"
    with pytest.raises(ValueError):
        check("", timeout=0)


def test_verifier_cannot_be_in_agent_workspace(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    script = work / "acceptance.py"
    script.write_text("", encoding="utf-8")
    with pytest.raises(ValueError):
        verify(work, script)
