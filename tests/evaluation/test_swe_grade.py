"""Synthetic scoring checks. No SWE-bench installation, fixture or Docker required."""

from hashlib import sha256
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from src.evaluation import swe_grade as swe


@pytest.fixture
def scores():
    targets = {"FAIL_TO_PASS": ["fixed", "broken"], "PASS_TO_PASS": ["stable"]}
    report = {
        "patch_successfully_applied": True, "resolved": False,
        "tests_status": {
            "FAIL_TO_PASS": {"success": ["fixed"], "failure": ["broken"]},
            "PASS_TO_PASS": {"success": ["stable"], "failure": []},
        },
    }
    return report, targets, {"fixed": "PASSED", "broken": "FAILED", "stable": "SKIPPED"}


def test_counts_only_expected_tests_and_preserves_skips(scores):
    report, targets, statuses = scores
    statuses["unrelated"] = "FAILED"
    assert swe._counts(*scores) == {
        "fail_to_pass": {"passed": 1, "total": 2}, "pass_to_pass": {"passed": 1, "total": 1},
        "passed": 2, "tests": 3, "failed": ["broken"], "skipped": ["stable"],
        "resolved": False, "verdict": "fail",
    }
    report["tests_status"]["FAIL_TO_PASS"] = {"success": targets["FAIL_TO_PASS"], "failure": []}
    report["resolved"] = True
    statuses.update(broken="PASSED", stable="PASSED")
    result = swe._counts(*scores)
    assert result["verdict"] == "pass" and result["passed"] == 3 and not result["failed"]


def test_counts_rejects_inconsistent_evidence(scores):
    report, targets, statuses = scores
    with pytest.raises(ValueError, match="no valid test run"):
        swe._counts({}, targets, statuses)
    with pytest.raises(ValueError, match="resolution"):
        swe._counts(dict(report, resolved=True), targets, statuses)
    with pytest.raises(ValueError, match="missing"):
        swe._counts(report, targets, {"stable": "SKIPPED"})
    # A duplicated id must not compensate for a missing one, even at equal totals.
    report["tests_status"]["FAIL_TO_PASS"]["failure"] = ["fixed"]
    with pytest.raises(ValueError, match="Incomplete"):
        swe._counts(*scores)


def test_refuses_unpinned_inputs(tmp_path):
    instance = tmp_path / "instance.json"
    instance.write_bytes(b"{}")
    with pytest.raises(ValueError, match="Unexpected instance"):
        swe.load_instance(instance)
    wheel = tmp_path / (next(iter(swe.WHEELS)) + "-py3-none-any.whl")
    wheel.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="Unexpected wheel"):
        swe.wheel_bundle(tmp_path)


def test_pin_checked_by_content_and_pilot_cannot_switch_cases(tmp_path, monkeypatch):
    case = "pytest-dev__pytest-99999"
    path = tmp_path / (swe.CASE + ".json")
    row = dict(instance_id=case, base_commit="abc")
    path.write_bytes(json.dumps(row).encode())
    pin = dict(instance_sha=sha256(path.read_bytes()).hexdigest(), commit="abc")
    monkeypatch.setitem(swe._PINS, case, pin)
    assert swe.load_instance(path, expected=None) == swe.load_instance(path, expected=case) == row
    with pytest.raises(ValueError, match="Unexpected instance"):
        swe.load_instance(path)
    pin["commit"] = "wrong"
    with pytest.raises(ValueError, match="commit mismatch"):
        swe.load_instance(path, expected=None)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Unexpected instance"):
        swe.load_instance(path, expected=None)


@pytest.mark.parametrize("fault,reason", [
    ("pilot", None), ("second_case", None),
    ("timeout", "timed out"), ("invalid_log", "No valid test exit code"),
    ("invalid_exit", "No valid test exit code"), ("incomplete_report", "no valid test run"),
])
def test_grade_case_selection_and_errors(tmp_path, monkeypatch, scores, fault, reason):
    report, targets, statuses = scores
    case = "pytest-dev__pytest-99999" if fault == "second_case" else swe.CASE
    if case != swe.CASE:
        monkeypatch.setitem(swe._PINS, case, dict(instance_sha="b" * 64, image_id="sha256:" + "a" * 64))
    pin = swe._PINS[case]
    if fault == "incomplete_report":
        report["tests_status"] = {}

    def run(script, commit, patch, log, timeout, bundle, *, image):
        assert patch == b"" and image == pin["image_id"]
        if fault == "timeout":
            raise subprocess.TimeoutExpired("synthetic", timeout)
        log.write_bytes(b"Successfully installed pytest-1.0\n")

    monkeypatch.setattr(swe, "version", lambda _: swe.HARNESS)
    monkeypatch.setattr(swe, "load_instance", lambda _, expected: dict(targets, base_commit="abc", instance_id=case))
    monkeypatch.setattr(swe, "wheel_bundle", lambda _: b"")
    monkeypatch.setattr(swe, "_run", run)
    monkeypatch.setitem(sys.modules, "swebench.harness.utils", SimpleNamespace(
        make_test_spec=lambda _: SimpleNamespace(eval_script="synthetic"),
    ))
    monkeypatch.setitem(sys.modules, "swebench.harness.grading", SimpleNamespace(
        get_eval_report=lambda spec, pred, *_: {pred["instance_id"]: report},
        get_logs_eval=lambda *_: (statuses, fault != "invalid_log"),
        parse_test_exit_code=lambda _: 2 if fault == "invalid_exit" else 1,
    ))
    out = tmp_path / "run"
    result = swe.grade(tmp_path / "instance.json", "baseline", out)
    assert result["instance_id"] == case and result["image_id"] == pin["image_id"]
    if reason is not None:
        assert result["verdict"] == "error" and reason in result["error"]
        assert "passed" not in result
    else:
        assert result["verdict"] == "fail" and result["passed"] == 2
        image, digest = (swe.IMAGE, swe.INSTANCE_SHA) if case == swe.CASE else (pin["image_id"], pin["instance_sha"])
        suite = swe.HARNESS + image + digest + "synthetic" + swe._RUN + json.dumps(swe.WHEELS, sort_keys=True)
        assert result["suite_sha256"] == sha256(suite.encode()).hexdigest()
    assert json.loads((out / "result.json").read_text(encoding="utf-8")) == result
