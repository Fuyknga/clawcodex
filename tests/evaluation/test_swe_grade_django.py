"""Synthetic Django verifier receipts, without an LLM, Docker or task data."""
from hashlib import sha256
import json
import sys
from types import SimpleNamespace

import pytest

from src.evaluation import swe_grade as swe


_OUTPUT = """Successfully installed Django-4.0.dev1
+ : '>>>>> Start Test Output'
Ran 2 tests in 0.100s
+ : '>>>>> End Test Output'
"""


@pytest.mark.parametrize("setup", ["Django-4.0", "django-4.0", "asgiref-3.8 django-4.0 sqlparse-0.5"])
def test_django_editable_name_variants(setup):
    swe._check_django_run(_OUTPUT.replace("Django-4.0.dev1", setup))


@pytest.mark.parametrize("invalid", [
    _OUTPUT.replace("Django-", "pytest-"),
    _OUTPUT.replace("Django-", "django_extensions-"),
    _OUTPUT.replace("Successfully", "+ echo Successfully"),
    _OUTPUT.replace("Ran 2", "Ran 0"),
    _OUTPUT.replace("End Test Output", "interrupted"),
    "Ran 2 tests in 0.1s\n" + _OUTPUT.replace("Ran 2", "No"),
    _OUTPUT.replace("Ran 2", "Interrupted") + "Ran 2 tests in 0.1s\n",
])
def test_django_requires_install_and_completion_inside_markers(invalid):
    with pytest.raises(ValueError):
        swe._check_django_run(invalid)


@pytest.mark.parametrize("scenario,verdict", [
    ("before", "fail"), ("fixed", "pass"), ("missing", "error"),
    ("empty_controls", "error"), ("skipped", "error"), ("bad_exit", "error"),
])
def test_grade_django_with_pinned_case(tmp_path, monkeypatch, scenario, verdict):
    case = "django__django-00000"
    instance = tmp_path / "private" / "task.json"
    instance.parent.mkdir()
    controls = [] if scenario == "empty_controls" else ["stable"]
    row = dict(instance_id=case, repo="django/django", base_commit="abc",
               FAIL_TO_PASS=["target"], PASS_TO_PASS=controls)
    instance.write_bytes(json.dumps(row).encode())
    pin = dict(instance_sha=sha256(instance.read_bytes()).hexdigest(),
               image_id="sha256:" + "a"*64, commit="abc")
    monkeypatch.setitem(swe._PINS, case, pin)
    resolved = scenario != "before"
    report = {
        "patch_successfully_applied": True, "resolved": resolved,
        "tests_status": {
            "FAIL_TO_PASS": {"success": ["target"] if resolved else [],
                             "failure": [] if resolved else ["target"]},
            "PASS_TO_PASS": {"success": controls, "failure": []},
        },
    }
    statuses = {"target": "PASSED" if resolved else "FAILED"}
    if scenario != "missing":
        statuses["stable"] = "SKIPPED" if scenario == "skipped" else "PASSED"
    code = int(not resolved or scenario == "bad_exit")

    def run(script, commit, patch, log, timeout, bundle, *, image):
        assert image == pin["image_id"] and commit == "abc"
        log.write_bytes(_OUTPUT.encode())

    monkeypatch.setattr(swe, "version", lambda _: swe.HARNESS)
    monkeypatch.setattr(swe, "wheel_bundle", lambda _: b"")
    monkeypatch.setattr(swe, "_run", run)
    monkeypatch.setitem(sys.modules, "swebench.harness.utils", SimpleNamespace(
        make_test_spec=lambda _: SimpleNamespace(eval_script="synthetic"),
    ))
    monkeypatch.setitem(sys.modules, "swebench.harness.grading", SimpleNamespace(
        get_eval_report=lambda *_: {case: report},
        get_logs_eval=lambda *_: (statuses, True),
        parse_test_exit_code=lambda _: code,
    ))
    result = swe.grade(instance, "baseline", tmp_path / "out")
    assert result["verdict"] == verdict
    if verdict == "error":
        assert "passed" not in result
    else:
        assert result["passed"] == 1 + int(resolved)
        assert result["tests"] == 2
