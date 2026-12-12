"""Run a trusted unittest verifier against a disposable copy, never in the Agent.

The child process isolates imports and ordinary environment variables, not OS
access. Both the test script and the code it imports must be trusted locally.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


class _Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.passed = 0
        self.test_ids = []

    def startTest(self, test):
        self.test_ids.append(test.id())
        super().startTest(test)

    def addSuccess(self, test):
        self.passed += 1


def _run_tests(script: Path) -> dict:
    # Discover cases without invoking the script's optional unittest.main().
    # Its stdout, exit code alone, and user-controlled log lines are not scores.
    sys.path[:0] = [str(script.parent / "work"), str(script.parent)]
    spec = importlib.util.spec_from_file_location("acceptance", script)
    if spec is None or spec.loader is None:
        raise ImportError("Expected a Python verifier")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    suite = unittest.TestLoader().loadTestsFromModule(module)
    result = _Results()
    suite.run(result)

    # A subtest's ID can contain input values. Report the enclosing case only.
    def name(test):
        parent = getattr(test, "test_case", None)
        return (parent if isinstance(parent, unittest.TestCase) else test).id()

    failed = sorted({name(t) for t, _ in result.failures} | {name(t) for t in result.unexpectedSuccesses})
    errors = sorted({name(t) for t, _ in result.errors})
    report = {
        "tests": result.testsRun,
        # Equal counts alone cannot establish that two suites covered the same cases.
        "suite_sha256": hashlib.sha256(json.dumps(sorted(result.test_ids)).encode()).hexdigest(),
        "passed": result.passed,
        "failed": failed,
        "errors": errors,
        "skipped": len(result.skipped) + len(result.expectedFailures),
    }
    if errors:
        return dict(report, verdict="error", reason="test_error")
    if failed:
        return dict(report, verdict="fail")
    if not result.passed:
        return dict(report, verdict="error", reason="no_tests_executed")
    if report["skipped"]:
        return dict(report, verdict="incomplete", reason="incomplete_coverage")
    return dict(report, verdict="pass")


def verify(workspace: Path, verifier: Path, *, timeout: float = 60) -> dict:
    """Check a staged work/ and sibling Python script using an isolated interpreter."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Verification timeout must be positive and finite")
    workspace, verifier = workspace.resolve(), verifier.resolve()
    if workspace != verifier.parent / "work" or not workspace.is_dir() or not verifier.is_file():
        raise ValueError("Verification needs a work/ directory and a sibling Python script")

    start = time.monotonic()
    report = dict(verdict="error", tests=0, passed=0, failed=[], errors=[], skipped=0)
    with tempfile.TemporaryDirectory(prefix="clawcodex-verify-") as tmp:
        output = Path(tmp) / "result.json"
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "PATH", "LANG") if k in os.environ}
        env.update(TEMP=tmp, TMP=tmp, TMPDIR=tmp, HOME=tmp, USERPROFILE=tmp)
        try:
            subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), str(verifier), str(output)],
                cwd=workspace.parent, env=env, timeout=timeout, check=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            report = json.loads(output.read_text(encoding="utf-8"))
        except subprocess.TimeoutExpired:
            report.update(verdict="timeout", reason="verifier_timeout")
        except (OSError, subprocess.CalledProcessError, ValueError):
            report.update(reason="verifier_process_error")
    report["duration_ms"] = round((time.monotonic() - start) * 1000)
    return report


if __name__ == "__main__":
    script, destination = map(Path, sys.argv[1:])
    sys.argv = [str(script)]
    try:
        outcome = _run_tests(script)
    except Exception:
        outcome = dict(verdict="error", reason="verifier_load_error", tests=0, passed=0, failed=[], errors=[], skipped=0)
    destination.write_text(json.dumps(outcome), encoding="utf-8")
